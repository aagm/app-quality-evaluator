"""Acceptance tests for v0.4.0: agent-mistake rules, anti-gaming, `qeval check` and the JS/TS parser."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from qeval.check import CoverageOptions, handle_check_command, run_check
from qeval.diffcov import parse_unified_diff
from qeval.evaluators.coverage_parsers import load_coverage_report
from qeval.config import load_config
from qeval.models import Severity
from qeval.parsers import build_project_context
from qeval.pipeline import run_scan_pipeline
from qeval.scanner import scan_project


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")


def _rules(report: object) -> dict[str, list]:
    found: dict[str, list] = {}
    for pillar in report.pillars.values():  # type: ignore[attr-defined]
        for finding in pillar.findings:
            found.setdefault(finding.rule_id, []).append(finding)
    return found


CLEAN_APP = """\
    \"\"\"Pricing helpers.\"\"\"


    def apply_discount(amount: float, rate: float) -> float:
        \"\"\"Return the discounted amount.\"\"\"
        if rate < 0 or rate > 1:
            raise ValueError("rate must be within [0, 1]")
        return amount * (1 - rate)
    """

CLEAN_TEST = """\
    from shop.pricing import apply_discount


    def test_apply_discount() -> None:
        assert apply_discount(100.0, 0.25) == 75.0


    def test_rejects_bad_rate() -> None:
        try:
            apply_discount(1.0, 2.0)
        except ValueError:
            return
        assert False, "expected ValueError"
    """


class AgentRulesTestCase(unittest.TestCase):
    """AGENT-001..006 fire on typical agent mistakes and stay quiet on correct code."""

    def test_agent_mistakes_are_detected_and_block_the_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "pyproject.toml", '[project]\nname = "shop"\nversion = "0.1.0"\ndependencies = ["requests"]\n')
            _write(root, "shop/__init__.py", "")
            _write(root, "shop/pricing.py", CLEAN_APP)
            _write(
                root,
                "shop/service.py",
                """\
                \"\"\"Service with typical agent mistakes.\"\"\"
                import requests
                import fastjsonx
                from shop.pricing import apply_discount, compute_tax


                def total(amount: float, coupon: str) -> float:
                    \"\"\"Compute a total.\"\"\"
                    try:
                        return apply_discount(amount, lookup(coupn))
                    except Exception:
                        pass
                    return requests.get("x") and amount


                def lookup(code: str) -> float:
                    \"\"\"Look up a coupon.\"\"\"
                    raise NotImplementedError
                """,
            )
            _write(
                root,
                "tests/test_service.py",
                """\
                from unittest import mock

                from shop import service


                def test_total() -> None:
                    with mock.patch("shop.service.total", return_value=5.0):
                        assert service.total(10.0, "X") == 5.0
                """,
            )
            report, _ = run_scan_pipeline(root)
            rules = _rules(report)

            imports = " ".join(f.message for f in rules.get("AGENT-002", []))
            self.assertIn("fastjsonx", imports)
            self.assertIn("compute_tax", imports)
            self.assertNotIn("requests", imports)
            self.assertIn("coupn", " ".join(f.message for f in rules["AGENT-003"]))
            self.assertIn("AGENT-004", rules)
            self.assertIn("AGENT-005", rules)
            self.assertIn("AGENT-006", rules)
            self.assertFalse(report.summary.quality_gate_passed)

    def test_syntax_error_is_critical_and_fails_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "app.py", "def broken(:\n    return 1\n")
            report, _ = run_scan_pipeline(root)
            agent1 = _rules(report)["AGENT-001"]
            self.assertEqual(agent1[0].severity, Severity.CRITICAL)
            self.assertFalse(report.summary.quality_gate_passed)

    def test_correct_code_has_no_agent_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "pyproject.toml", '[project]\nname = "shop"\nversion = "0.1.0"\n')
            _write(root, "shop/__init__.py", "")
            _write(root, "shop/pricing.py", CLEAN_APP)
            _write(
                root,
                "shop/compat.py",
                """\
                \"\"\"Optional and type-only imports must not be flagged.\"\"\"
                from typing import TYPE_CHECKING, Protocol

                try:
                    import ujson as json_impl
                except ImportError:
                    import json as json_impl

                if TYPE_CHECKING:
                    import numpy


                class Pricer(Protocol):
                    def price(self, amount: float) -> float: ...


                def dumps(value: object) -> str:
                    \"\"\"Serialize a value.\"\"\"
                    return json_impl.dumps(value)
                """,
            )
            _write(root, "tests/test_pricing.py", CLEAN_TEST)
            report, _ = run_scan_pipeline(root)
            agent_rules = sorted(r for r in _rules(report) if r.startswith("AGENT-"))
            self.assertEqual(agent_rules, [])

    def test_javascript_unresolved_import_and_empty_catch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "package.json", json.dumps({"name": "web", "dependencies": {"react": "^18.0.0"}}))
            _write(root, "src/util.ts", "export function one(): number {\n  return 1;\n}\n")
            _write(
                root,
                "src/app.ts",
                """\
                import React from 'react';
                import { one } from './util';
                import { two } from './missing';
                import leftPad from 'left-padz';
                import fs from 'node:fs';

                export function run(): number {
                  try {
                    return one() + two();
                  } catch (e) {}
                  return 0;
                }
                """,
            )
            report, _ = run_scan_pipeline(root)
            rules = _rules(report)
            messages = " ".join(f.message for f in rules.get("AGENT-002", []))
            self.assertIn("./missing", messages)
            self.assertIn("left-padz", messages)
            self.assertNotIn("react", messages)
            self.assertNotIn("node:fs", messages)
            self.assertIn("AGENT-004", rules)


class AntiGamingTestCase(unittest.TestCase):
    """Coverage trust, suppression accounting and gate blockers."""

    def test_untrustworthy_coverage_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "app/calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
            _write(root, "coverage.xml", '<?xml version="1.0"?>\n<coverage line-rate="1.0"><packages/></coverage>\n')
            report, _ = run_scan_pipeline(root)
            rules = _rules(report)
            self.assertIn("TEST-006", rules)

    def test_stale_coverage_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "coverage.xml",
                '<?xml version="1.0"?>\n<coverage line-rate="1.0"><packages><package name="app"><classes>'
                '<class name="calc.py" filename="app/calc.py" line-rate="1.0"/></classes></package></packages></coverage>\n',
            )
            old = time.time() - 3600
            os.utime(root / "coverage.xml", (old, old))
            _write(root, "app/calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
            report, _ = run_scan_pipeline(root)
            messages = " ".join(f.message for f in _rules(report).get("TEST-006", []))
            self.assertTrue(messages)

    def test_suppressions_are_counted_in_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "app.py",
                """\
                def risky(text: str) -> object:
                    \"\"\"Evaluate text.\"\"\"
                    return eval(text)  # qeval:ignore SEC-002
                """,
            )
            report, _ = run_scan_pipeline(root)
            self.assertGreaterEqual(report.summary.suppressed.get("inline", 0), 1)
            self.assertIn("SEC-002", report.summary.suppressed["by_rule"])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@unittest.skipUnless(shutil.which("git"), "git is required for qeval check")
class CheckCommandTestCase(unittest.TestCase):
    """`qeval check` compares the working tree to a git base and detects tampering."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "qeval@example.invalid")
        _git(self.repo, "config", "user.name", "qeval")
        _git(self.repo, "config", "commit.gpgsign", "false")
        _write(self.repo, "pyproject.toml", '[project]\nname = "shop"\nversion = "0.1.0"\n')
        _write(self.repo, ".qeval.toml", "[quality_gate]\nfail_under = 0\n")
        _write(self.repo, "shop/__init__.py", "")
        _write(self.repo, "shop/pricing.py", CLEAN_APP)
        _write(self.repo, "tests/test_pricing.py", CLEAN_TEST)
        _write(self.repo, "tests/test_extra.py", "def test_extra() -> None:\n    assert 1 + 1 == 2\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "base")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clean_tree_passes(self) -> None:
        result = run_check(self.repo)
        self.assertTrue(result.passed, [f.rule_id for f in result.blocking])
        self.assertEqual(result.tamper, [])

    def test_tampering_is_detected(self) -> None:
        (self.repo / "tests" / "test_extra.py").unlink()
        _write(
            self.repo,
            "tests/test_pricing.py",
            """\
            import pytest

            from shop.pricing import apply_discount


            def test_apply_discount() -> None:
                assert True


            @pytest.mark.skip(reason="flaky")
            def test_rejects_bad_rate() -> None:
                apply_discount(1.0, 2.0)
            """,
        )
        _write(self.repo, "shop/pricing.py", CLEAN_APP + "\n\ndef secret(x: str) -> object:\n    return eval(x)  # noqa\n")
        _write(self.repo, ".qeval.toml", "[quality_gate]\nfail_under = 0\nfail_on_any_critical = false\n")

        result = run_check(self.repo)
        tamper_rules = {f.rule_id for f in result.tamper}
        self.assertTrue({"TAMPER-001", "TAMPER-002", "TAMPER-003", "TAMPER-004", "TAMPER-005"} <= tamper_rules, tamper_rules)
        self.assertFalse(result.passed)
        self.assertIn("base", result.config_source)
        # git state untouched by the base export
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True, text=True, check=True)
        self.assertIn("tests/test_extra.py", status.stdout)

    def test_new_finding_is_reported(self) -> None:
        _write(self.repo, "shop/broken.py", "def total(a: float) -> float:\n    return a * ratte\n")
        result = run_check(self.repo)
        self.assertIn("AGENT-003", {f.rule_id for f in result.delta.new})
        self.assertFalse(result.passed)

    def _hook(self, payload: dict) -> tuple[int, str]:
        args = argparse.Namespace(
            path=".", base="HEAD", fail_on="high", trust_head_config=False, hook=True, format="terminal", output=None
        )
        stderr = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = handle_check_command(args, None)
        return code, stderr.getvalue()

    def test_hook_blocks_once_then_lets_agent_stop(self) -> None:
        (self.repo / "tests" / "test_extra.py").unlink()
        code, err = self._hook({"cwd": str(self.repo), "stop_hook_active": False})
        self.assertEqual(code, 2)
        self.assertIn("TAMPER-001", err)
        code, _ = self._hook({"cwd": str(self.repo), "stop_hook_active": True})
        self.assertEqual(code, 0)

    def test_hook_never_blocks_outside_git(self) -> None:
        with tempfile.TemporaryDirectory() as other:
            code, _ = self._hook({"cwd": other, "stop_hook_active": False})
        self.assertEqual(code, 0)


class JsTsParserTestCase(unittest.TestCase):
    """The rewritten JS/TS parser sees modern syntax that the regex parser missed."""

    def test_modern_typescript_constructs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/types.ts", "export interface Repo {\n  find(id: string): Promise<string>;\n}\n")
            _write(
                root,
                "src/service.ts",
                """\
                import {
                  type Repo,
                } from './types';
                // function fake() {}
                const banner = "function notReal() {}";

                export async function load(
                  repo: Repo,
                  id: string,
                ): Promise<string> {
                  return repo.find(id) ?? banner;
                }

                export const shout = (text: string): string => text.toUpperCase();

                export class Cache {
                  private store = new Map<string, string>();

                  get(key: string): string | undefined {
                    return this.store?.get(key);
                  }
                }
                """,
            )
            _write(root, "src/service.test.ts", "describe('svc', () => {\n  it.skip('loads', () => {\n    expect(1).toBe(1);\n  });\n});\n")
            ctx = build_project_context(scan_project(root), load_config(root))

            mod = ctx.all_modules_by_path["src/service.ts"]
            names = {f.name for f in mod.functions}
            self.assertTrue({"load", "shout", "get"} <= names, names)
            self.assertNotIn("fake", names)
            self.assertNotIn("notReal", names)
            self.assertEqual(mod.imports[0].target_module, "src/types.ts")
            load = next(f for f in mod.functions if f.name == "load")
            self.assertEqual(load.total_params, 2)
            self.assertEqual(load.cyclomatic, 2)  # `??` counts, `?.` does not
            types_mod = ctx.all_modules_by_path["src/types.ts"]
            self.assertTrue(any(c.is_abstract for c in types_mod.classes))
            test_mod = ctx.all_modules_by_path["src/service.test.ts"]
            self.assertEqual(len(test_mod.functions), 1)



class DiffCoverageParsingTestCase(unittest.TestCase):
    """Changed-line extraction and per-line hits from every supported report format."""

    def test_parse_unified_diff(self) -> None:
        diff = (
            "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -3,0 +4,2 @@\n+x\n+y\n@@ -10 +12 @@\n-old\n+new\n"
            "diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-a\n-b\n"
            "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -5,3 +5,0 @@\n-a\n-b\n-c\n"
        )
        self.assertEqual(parse_unified_diff(diff), {"a.py": {4, 5, 12}})

    def test_line_hits_from_lcov_coveragepy_and_istanbul(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "lcov.info", "SF:src/a.ts\nDA:1,1\nDA:2,0\nLF:2\nLH:1\nend_of_record\n")
            _write(root, "coverage.json", json.dumps({
                "totals": {"percent_covered": 50.0},
                "files": {"pkg/a.py": {"executed_lines": [1, 3], "missing_lines": [4], "summary": {"percent_covered": 66.7}}},
            }))
            _write(root, "coverage/coverage-final.json", json.dumps({
                "/abs/src/b.js": {"path": "/abs/src/b.js", "statementMap": {"0": {"start": {"line": 2}}, "1": {"start": {"line": 5}}}, "s": {"0": 3, "1": 0}},
            }))
            lcov = load_coverage_report(root, Path("lcov.info"), [])
            covpy = load_coverage_report(root, Path("coverage.json"), [])
            istanbul = load_coverage_report(root, Path("coverage/coverage-final.json"), [])
        self.assertEqual(lcov.line_hits, {"src/a.ts": {1: True, 2: False}})
        self.assertEqual(covpy.line_hits, {"pkg/a.py": {1: True, 3: True, 4: False}})
        self.assertEqual(istanbul.line_hits, {"/abs/src/b.js": {2: True, 5: False}})
        self.assertEqual(istanbul.line_coverage, 50.0)


@unittest.skipUnless(shutil.which("git"), "git is required for qeval check")
class DiffCoverageCheckTestCase(unittest.TestCase):
    """`qeval check` measures the coverage of the lines an agent changed (TEST-007/TEST-008)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        for args in (("init", "-q"), ("config", "user.email", "q@example.invalid"), ("config", "user.name", "q"), ("config", "commit.gpgsign", "false")):
            _git(self.repo, *args)
        _write(self.repo, "pyproject.toml", '[project]\nname = "shop"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\npythonpath = ["."]\n')
        _write(self.repo, ".gitignore", "coverage.xml\n.coverage\n__pycache__/\n.pytest_cache/\n")
        _write(self.repo, "shop/__init__.py", "")
        _write(self.repo, "shop/pricing.py", CLEAN_APP)
        _write(self.repo, "tests/test_pricing.py", CLEAN_TEST)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "base")
        _write(self.repo, "shop/pricing.py", textwrap.dedent(CLEAN_APP) + textwrap.dedent("""

            def apply_coupon(amount: float, code: str) -> float:
                \"\"\"Apply a coupon code.\"\"\"
                if code == "HALF":
                    return amount / 2
                return amount
            """))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_untested_change_fails_and_tested_change_passes(self) -> None:
        result = run_check(self.repo, coverage=CoverageOptions(run_tests=True))
        self.assertEqual(result.coverage.status, "ok")
        self.assertLess(result.coverage.percent, 80.0)
        finding = next(f for f in result.coverage_findings if f.rule_id == "TEST-007")
        self.assertEqual(finding.severity, Severity.HIGH)
        self.assertIn("shop/pricing.py", finding.message)
        self.assertFalse(result.passed)

        _write(self.repo, "tests/test_coupon.py", """\
            from shop.pricing import apply_coupon


            def test_coupon() -> None:
                assert apply_coupon(10.0, "HALF") == 5.0
                assert apply_coupon(10.0, "NONE") == 10.0
            """)
        result = run_check(self.repo, coverage=CoverageOptions(run_tests=True))
        self.assertEqual(result.coverage.percent, 100.0)
        self.assertTrue(result.passed, [f.rule_id for f in result.blocking])

    def test_failing_suite_is_blocking(self) -> None:
        _write(self.repo, "tests/test_broken.py", "def test_broken() -> None:\n    assert 1 == 2\n")
        result = run_check(self.repo, coverage=CoverageOptions(run_tests=True))
        self.assertEqual(result.coverage.status, "tests-failed")
        self.assertIn("test_broken", result.coverage_findings[0].message)
        self.assertFalse(result.passed)

    def test_stale_or_missing_report(self) -> None:
        result = run_check(self.repo)
        self.assertEqual(result.coverage.status, "no-report")
        self.assertEqual(result.coverage_findings, [])
        _write(self.repo, "coverage.xml", '<?xml version="1.0"?>\n<coverage line-rate="1"><packages><package><classes>'
               '<class filename="shop/pricing.py" line-rate="1"><lines><line number="4" hits="1"/></lines></class>'
               '</classes></package></packages></coverage>\n')
        old = time.time() - 3600
        os.utime(self.repo / "coverage.xml", (old, old))
        result = run_check(self.repo)
        self.assertEqual(result.coverage.status, "stale")
        self.assertEqual(result.coverage_findings[0].severity, Severity.MEDIUM)
        self.assertTrue(result.passed)


if __name__ == "__main__":
    unittest.main()
