"""Unit tests for coverage formats, security rules, scoring, reporters, and CLI subcommands."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from qeval.cli import main, run_scan_pipeline
from qeval.evaluators.coverage_parsers import _resolve_test_command
from qeval.evaluators.tests_coverage import load_coverage_report
from qeval.models import Severity
from qeval.reporters import get_reporter


class EvaluatorsAndCliTestCase(unittest.TestCase):
    """Tests LCOV/JSON coverage, SAST rules, reporters, and `init`/`rules`/`explain` CLI."""

    def test_lcov_and_json_coverage_parsers(self) -> None:
        """Verify LCOV and coverage-summary.json parsers compute accurate line coverage."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lcov = root / "lcov.info"
            lcov.write_text("SF:a.ts\nLF:20\nLH:16\nBRF:10\nBRH:7\nend_of_record\n", encoding="utf-8")
            parsed_lcov = load_coverage_report(root, lcov, [])
            self.assertIsNotNone(parsed_lcov)
            self.assertEqual(parsed_lcov.line_coverage, 80.0)
            self.assertEqual(parsed_lcov.branch_coverage, 70.0)

            cov_json = root / "coverage-summary.json"
            cov_json.write_text(
                json.dumps({"total": {"lines": {"pct": 91.5}, "branches": {"pct": 82.0}}}),
                encoding="utf-8",
            )
            parsed_json = load_coverage_report(root, cov_json, [])
            self.assertIsNotNone(parsed_json)
            self.assertEqual(parsed_json.line_coverage, 91.5)

            py_cov = root / "coverage.json"
            py_cov.write_text(json.dumps({"totals": {"percent_covered": 84.25}}), encoding="utf-8")
            parsed_py = load_coverage_report(root, py_cov, [])
            self.assertIsNotNone(parsed_py)
            self.assertEqual(parsed_py.line_coverage, 84.25)

            from unittest.mock import patch

            (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            with patch("qeval.evaluators.coverage_parsers._find_uv_executable", return_value="/usr/local/bin/uv"):
                self.assertEqual(_resolve_test_command(root), ["/usr/local/bin/uv", "run", "pytest", "--cov", "--cov-report=xml"])

    def test_security_sast_crypto_and_hygiene_rules(self) -> None:
        """Verify SEC-002 (SQLi, shell=True, yaml.load), SEC-003 (md5, verify=False), SEC-004."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "requirements.txt").write_text("requests\nflask==3.0.0\n", encoding="utf-8")
            (root / "vuln.py").write_text(
                '"""Vulnerable module."""\n\n'
                "import hashlib\n"
                "import subprocess\n"
                "import yaml\n\n"
                "DEBUG = True\n\n"
                "def bad_ops(cursor, uid: str, raw: str, reqs) -> None:\n"
                '    """Unsafe calls."""\n'
                '    cursor.execute(f"SELECT * FROM users WHERE id = {uid}")\n'
                "    subprocess.run(uid, shell=True)\n"
                "    yaml.load(raw)\n"
                "    hashlib.md5(raw.encode())\n"
                '    reqs.get("https://example.com", verify=False)\n',
                encoding="utf-8",
            )

            report, _ = run_scan_pipeline(root)
            sec = report.pillars["security"]
            rule_ids = {f.rule_id for f in sec.findings}
            self.assertEqual(rule_ids, {"SEC-002", "SEC-003", "SEC-004"})
            self.assertTrue(any(f.severity == Severity.CRITICAL for f in sec.findings))
            self.assertFalse(report.summary.quality_gate_passed)

    def test_reporters_and_cli_subcommands(self) -> None:
        """Verify `qeval init`, `qeval rules`, `qeval explain`, Markdown and Terminal output."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text(
                '"""Clean module."""\n\ndef add(a: int, b: int) -> int:\n    """Add ints."""\n    return a + b\n',
                encoding="utf-8",
            )
            (root / "test_app.py").write_text(
                "from app import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
                encoding="utf-8",
            )

            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", str(root)]), 0)
            self.assertTrue((root / ".qeval.toml").exists())

            out_md = root / "REPORT.md"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["scan", str(root), "-f", "markdown", "-o", str(out_md)]), 0)
            self.assertIn("# Code Quality Report:", out_md.read_text(encoding="utf-8"))

            report, _ = run_scan_pipeline(root)
            terminal_text = get_reporter("terminal").render(report, verbose=True)
            self.assertIn("GLOBAL QUALITY SCORE", terminal_text)
            self.assertIn("Desglose por Pilares", terminal_text)

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main(["rules", "--format", "json"]), 0)
            rules_json = json.loads(buf.getvalue())
            self.assertTrue(any(r["rule_id"] == "OVER-001" for r in rules_json))

            buf_exp = io.StringIO()
            with redirect_stdout(buf_exp):
                self.assertEqual(main(["explain", "OVER-001"]), 0)
            self.assertIn("Speculative Generality", buf_exp.getvalue())

            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["explain", "NON-EXISTENT"]), 2)
                self.assertEqual(main(["scan", str(root / "missing_dir")]), 2)

    def test_env_example_and_env_var_urls_do_not_trigger_sec001(self) -> None:
        """Verify `.env.example` and `${VAR}` URL interpolations are excluded from SEC-001."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text("DATABASE_URL=postgres://user:secretpass@localhost:5432/db\n", encoding="utf-8")
            (root / "docker-compose.yml").write_text(
                "services:\n  db:\n    environment:\n      URL: postgres://app:${DB_PASS}@db:5432/app\n",
                encoding="utf-8",
            )
            (root / "app.py").write_text('"""Safe."""\n\ndef ok() -> int:\n    """Ok."""\n    return 1\n', encoding="utf-8")

            report, _ = run_scan_pipeline(root)
            sec_findings = [f for f in report.pillars["security"].findings if f.rule_id == "SEC-001"]
            self.assertEqual(sec_findings, [])


if __name__ == "__main__":
    unittest.main()
