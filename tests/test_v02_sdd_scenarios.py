"""Acceptance tests validating v0.2.0 Spec-Driven Development scenarios (Escenarios 7-10)."""

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

from qeval.cli import ScanOptions, run_scan_pipeline
from qeval.config import load_config
from qeval.evaluators.tests_pyramid import evaluate_test_pyramid
from qeval.models import Severity
from qeval.parsers import build_project_context
from qeval.reporters.markdown_reporter import MarkdownReporter
from qeval.reporters.terminal import TerminalReporter
from qeval.scanner import scan_project


class V02AcceptanceScenariosTestCase(unittest.TestCase):
    """Verify v0.2.0 rules across security, maintainability, architecture, Rust, and test hotspots."""

    def test_scenario_7_taint_tracking_xml_zipslip_prod_assert_and_sca(self) -> None:
        """Escenario 7: SQL/command taint tracking, XXE, Zip Slip, prod assert, and SCA."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text(
                textwrap.dedent(
                    """\
                    import subprocess
                    import tarfile
                    import xml.etree.ElementTree as ET


                    def handle_request(cursor: object, user_id: str, payload: str, archive_path: str, cmd_arg: str) -> None:
                        \"\"\"Simulate vulnerable handlers for taint, XXE, Zip Slip, and assert.\"\"\"
                        assert user_id != ""
                        query = f"SELECT * FROM users WHERE id = '{user_id}'"
                        cursor.execute(query)
                        cmd = "ls " + cmd_arg
                        subprocess.run(cmd, shell=True)
                        ET.fromstring(payload)
                        with tarfile.open(archive_path) as tf:
                            tf.extractall("/tmp/out")
                    """
                ),
                encoding="utf-8",
            )
            (root / "requirements.txt").write_text("requests==2.31.0\n", encoding="utf-8")
            (root / "uv.lock").write_text(
                'version = 1\n\n[[package]]\nname = "urllib3"\nversion = "1.26.18"\n',
                encoding="utf-8",
            )

            report, _ = run_scan_pipeline(root)
            sec_findings = report.pillars["security"].findings
            sec_rules = {f.rule_id for f in sec_findings}

            self.assertIn("SEC-002", sec_rules)
            self.assertIn("SEC-004", sec_rules)
            self.assertIn("SEC-005", sec_rules)

            sec002_titles = " ".join(f.title.lower() + " " + f.message.lower() for f in sec_findings if f.rule_id == "SEC-002")
            self.assertIn("sql", sec002_titles)
            self.assertIn("xml", sec002_titles)
            self.assertIn("extractall", sec002_titles)
            self.assertTrue(
                any(
                    f.rule_id == "SEC-002" and f.severity == Severity.CRITICAL and "subproceso" in f.title.lower()
                    for f in sec_findings
                )
            )

            sec004 = [f for f in sec_findings if f.rule_id == "SEC-004"]
            self.assertEqual(sec004[0].severity, Severity.LOW)

            sec005 = [f for f in sec_findings if f.rule_id == "SEC-005"]
            sec005_pkgs = " ".join(f.message for f in sec005)
            self.assertIn("requests", sec005_pkgs)
            self.assertIn("urllib3", sec005_pkgs)

    def test_scenario_8_dead_code_type2_clones_and_nested_functions(self) -> None:
        """Escenario 8: unused private symbols, Type-2 renamed-variable clones, and nested CC breakdown."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text(
                textwrap.dedent(
                    """\
                    def _legacy_unused_helper(x: int) -> int:
                        return x + 1


                    def compute_discount_a(price_a: float, qty_a: int) -> float:
                        total_a = 0.0
                        if qty_a > 10:
                            rate_a = 0.2
                        elif qty_a > 5:
                            rate_a = 0.1
                        else:
                            rate_a = 0.0
                        for idx_a in range(qty_a):
                            step_a = price_a * (1.0 - rate_a)
                            if step_a > 100.0:
                                total_a += step_a - 5.0
                            else:
                                total_a += step_a
                        return round(total_a, 2)


                    def compute_discount_b(price_b: float, qty_b: int) -> float:
                        total_b = 0.0
                        if qty_b > 10:
                            rate_b = 0.2
                        elif qty_b > 5:
                            rate_b = 0.1
                        else:
                            rate_b = 0.0
                        for idx_b in range(qty_b):
                            step_b = price_b * (1.0 - rate_b)
                            if step_b > 100.0:
                                total_b += step_b - 5.0
                            else:
                                total_b += step_b
                        return round(total_b, 2)


                    def crear_app() -> object:
                        def endpoint(a: int, b: int, c: int, d: int) -> int:
                            score = 0
                            if a > 0 and b > 0:
                                score += 1
                            if c > 0 or d > 0:
                                score += 2
                            for i in range(a):
                                if i % 2 == 0 and b > i:
                                    score += i
                                elif c > i or d > i:
                                    score -= 1
                                else:
                                    score += 3
                            if score > 10 and (a == 1 or b == 2):
                                return score
                            return 0

                        return endpoint
                    """
                ),
                encoding="utf-8",
            )

            report, _ = run_scan_pipeline(root)
            maint_findings = report.pillars["maintainability"].findings
            comp_findings = report.pillars["complexity"].findings

            dead_code = [f for f in maint_findings if f.rule_id == "MAINT-005"]
            self.assertTrue(any("_legacy_unused_helper" in f.message for f in dead_code))

            clones = [f for f in maint_findings if f.rule_id == "MAINT-003"]
            self.assertTrue(len(clones) >= 1)

            nested_comp = [f for f in comp_findings if f.rule_id == "COMP-001"]
            self.assertTrue(any("crear_app.endpoint" in f.message for f in nested_comp))

    def test_scenario_9_lcom4_layer_boundaries_and_rust_architecture(self) -> None:
        """Escenario 9: LCOM4 cohesion split, layer boundary violations, and Rust trait/cycle rules."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".qeval.toml").write_text(
                textwrap.dedent(
                    """\
                    [[architecture.forbidden_imports]]
                    from_pattern = "services/*.py"
                    to_pattern = "infra/*.py"
                    """
                ),
                encoding="utf-8",
            )
            (root / "domain").mkdir()
            (root / "api").mkdir()
            (root / "services").mkdir()
            (root / "infra").mkdir()

            (root / "api" / "routes.py").write_text("ROUTE = '/orders'\n", encoding="utf-8")
            (root / "domain" / "order.py").write_text(
                textwrap.dedent(
                    """\
                    from api.routes import ROUTE


                    class DisconnectedManager:
                        \"\"\"Class with two unrelated groups of attributes/methods (6 methods, 4 attrs, LCOM4 = 2).\"\"\"

                        def set_a1(self, val: int) -> None:
                            self.a1 = val

                        def set_a2(self, val: int) -> None:
                            self.a2 = val

                        def sum_a(self) -> int:
                            return self.a1 + self.a2

                        def set_b1(self, name: str) -> None:
                            self.b1 = name

                        def set_b2(self, name: str) -> None:
                            self.b2 = name

                        def join_b(self) -> str:
                            return f"{self.b1}:{self.b2}"
                    """
                ),
                encoding="utf-8",
            )
            (root / "infra" / "db.py").write_text("DSN = 'sqlite:///:memory:'\n", encoding="utf-8")
            (root / "services" / "worker.py").write_text("from infra.db import DSN\n", encoding="utf-8")

            report, _ = run_scan_pipeline(root)
            comp_findings = report.pillars["complexity"].findings
            self.assertTrue(any(f.rule_id == "COMP-003" and "DisconnectedManager" in f.message for f in comp_findings))

            arch3 = [f for f in comp_findings if f.rule_id == "ARCH-003"]
            arch3_files = {f.file_path for f in arch3}
            self.assertIn("domain/order.py", arch3_files)
            self.assertIn("services/worker.py", arch3_files)

        with tempfile.TemporaryDirectory() as rust_tmp:
            rroot = Path(rust_tmp)
            (rroot / "src").mkdir()
            (rroot / "src" / "a.rs").write_text(
                textwrap.dedent(
                    """\
                    use crate::b::Beta;

                    pub trait EnginePort {
                        fn run(&self);
                    }

                    pub struct DefaultEngine;

                    impl EnginePort for DefaultEngine {
                        fn run(&self) {}
                    }
                    """
                ),
                encoding="utf-8",
            )
            (rroot / "src" / "b.rs").write_text(
                "use crate::a::EnginePort;\npub struct Beta;\n",
                encoding="utf-8",
            )

            rust_report, _ = run_scan_pipeline(rroot)
            rust_comp = rust_report.pillars["complexity"]
            rust_rules = {f.rule_id for f in rust_comp.findings}
            self.assertIn("ARCH-002", rust_rules)
            self.assertIn("OVER-001", rust_rules)
            self.assertGreaterEqual(len(rust_comp.dependency_graph.circular_cycles), 1)

    def test_scenario_10_hotspot_coverage_and_tautological_sleep_tests(self) -> None:
        """Escenario 10: Hotspot coverage (CC > 10 with <40% file coverage) plus sleep/tautology smells."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "src" / "engine.py").write_text(
                textwrap.dedent(
                    """\
                    def complex_router(a: int, b: int, c: int, d: int, e: int) -> int:
                        \"\"\"Complex function exceeding default max_cyclomatic.\"\"\"
                        total = 0
                        if a > 0 and b > 0:
                            total += 1
                        if c > 0 or d > 0:
                            total += 2
                        for i in range(e):
                            if i % 2 == 0 and a > i:
                                total += i
                            elif b > i or c > i:
                                total -= 1
                            else:
                                total += 3
                        if total > 5 and (d == 1 or e == 2):
                            return total
                        return 0
                    """
                ),
                encoding="utf-8",
            )
            (root / "tests" / "test_engine.py").write_text(
                textwrap.dedent(
                    """\
                    import time


                    def test_trivial_sleep() -> None:
                        time.sleep(0.01)
                        assert True
                    """
                ),
                encoding="utf-8",
            )
            cov_xml = root / "coverage.xml"
            cov_xml.write_text(
                textwrap.dedent(
                    """\
                    <?xml version="1.0" ?>
                    <coverage line-rate="0.30" branch-rate="0.25">
                      <packages>
                        <package name="src">
                          <classes>
                            <class name="engine.py" filename="src/engine.py" line-rate="0.30" />
                          </classes>
                        </package>
                      </packages>
                    </coverage>
                    """
                ),
                encoding="utf-8",
            )

            report, _ = run_scan_pipeline(root, ScanOptions(coverage_file=cov_xml))
            test_findings = report.pillars["tests"].findings

            hotspots = [f for f in test_findings if f.rule_id == "TEST-004"]
            self.assertEqual(len(hotspots), 1)
            self.assertEqual(hotspots[0].severity, Severity.HIGH)
            self.assertIn("complex_router", hotspots[0].message)

            smells = [f for f in test_findings if f.rule_id == "TEST-003"]
            smell_titles = " ".join(f.title.lower() for f in smells)
            self.assertIn("tautológica", smell_titles)
            self.assertIn("time.sleep", smell_titles)

    def test_scenario_11_test_pyramid_classification_gherkin_and_ice_cream_cone(self) -> None:
        """Escenario 11: Pirámide de tests (unit, integration, e2e, uat_bdd/.feature) y TEST-005."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "features").mkdir()
            (root / "e2e").mkdir()
            (root / "tests").mkdir()
            (root / "tests" / "integration").mkdir()
            (root / "tests" / "unit").mkdir()

            (root / "src" / "app.py").write_text(
                "def total(x: int) -> int:\n    \"\"\"Return input.\"\"\"\n    return x\n",
                encoding="utf-8",
            )
            (root / "features" / "checkout.feature").write_text(
                textwrap.dedent(
                    """\
                    Feature: Checkout
                      Scenario: Valid order
                        Given an order item
                        When user confirms checkout
                        Then order status is CONFIRMED

                      Scenario: Missing assertion
                        Given an order item
                        When nothing is verified
                    """
                ),
                encoding="utf-8",
            )
            (root / "e2e" / "test_browser_checkout.py").write_text(
                textwrap.dedent(
                    """\
                    from unittest.mock import patch


                    @patch("mod.gateway")
                    @patch("mod.mailer")
                    def test_checkout_flow(page: object, m1: object, m2: object) -> None:
                        assert page is not None and m1 is not None and m2 is not None
                    """
                ),
                encoding="utf-8",
            )
            (root / "tests" / "integration" / "test_api_orders.py").write_text(
                textwrap.dedent(
                    """\
                    from fastapi.testclient import TestClient


                    def test_create_order() -> None:
                        assert TestClient is not None


                    def test_get_order() -> None:
                        assert isinstance("ok", str)
                    """
                ),
                encoding="utf-8",
            )
            (root / "tests" / "unit" / "test_math.py").write_text(
                "def test_add() -> None:\n    assert 1 + 1 == 2\n",
                encoding="utf-8",
            )

            report, _ = run_scan_pipeline(root)
            tests_pillar = report.pillars["tests"]
            metrics_by_id = {m.id: m.value for m in tests_pillar.metrics}
            self.assertAlmostEqual(float(metrics_by_id["TEST-005-UNIT"]), 16.7, places=1)
            self.assertEqual(metrics_by_id["TEST-005-INT"], 2)
            self.assertEqual(metrics_by_id["TEST-005-E2E"], 3)

            t5_titles = " ".join(f.title.lower() for f in tests_pillar.findings if f.rule_id == "TEST-005")
            self.assertIn("invertida", t5_titles)
            self.assertIn("exceso de mocks", t5_titles)

            ghost_gherkin = [
                f for f in tests_pillar.findings
                if f.rule_id == "TEST-003" and f.file_path == "features/checkout.feature"
            ]
            self.assertEqual(len(ghost_gherkin), 1)
            self.assertIn("Missing assertion", ghost_gherkin[0].message)

            ctx = build_project_context(scan_project(root), load_config(root))
            evaluate_test_pyramid(ctx)
            kinds = {m.rel_path: m.test_kind for m in ctx.test_modules}
            self.assertEqual(kinds["features/checkout.feature"], "uat_bdd")
            self.assertEqual(kinds["e2e/test_browser_checkout.py"], "e2e")
            self.assertEqual(kinds["tests/integration/test_api_orders.py"], "integration")
            self.assertEqual(kinds["tests/unit/test_math.py"], "unit")

    def test_scenario_12_modern_idioms_maint006_and_live_osv_vulns_sec005(self) -> None:
        """Escenario 12: Modern idioms (MAINT-006) y vulnerabilidades live OSV.dev con caché 24h (SEC-005)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "web").mkdir()
            (root / "src" / "legacy_sdk.py").write_text(
                textwrap.dedent(
                    """\
                    from datetime import datetime
                    from typing import List, Optional
                    import google.generativeai


                    @app.on_event("startup")
                    async def on_start() -> None:
                        \"\"\"Deprecated FastAPI event hook.\"\"\"
                        return None


                    class ItemModel:
                        \"\"\"Simulated Pydantic v1 model usage.\"\"\"

                        @validator("name")
                        def check_name(cls, val: str) -> str:
                            return val


                    def build_items(raw: dict[str, object]) -> List[Optional[str]]:
                        \"\"\"Deprecated utcnow and parse_obj usage.\"\"\"
                        _ = datetime.utcnow()
                        _parsed = ItemModel.parse_obj(raw)
                        return [None]
                    """
                ),
                encoding="utf-8",
            )
            (root / "web" / "app.js").write_text(
                "var legacyCount = 1;\nconst copy = JSON.parse(JSON.stringify(obj));\n",
                encoding="utf-8",
            )
            (root / "uv.lock").write_text(
                'version = 1\n\n[[package]]\nname = "fastapi"\nversion = "0.100.0"\n',
                encoding="utf-8",
            )
            (root / "Cargo.lock").write_text(
                'version = 3\n\n[[package]]\nname = "hyper"\nversion = "0.14.10"\n',
                encoding="utf-8",
            )

            fetch_calls: list[list[dict[str, object]]] = []

            def fake_osv_fetcher(queries: list[dict[str, object]]) -> dict[str, object]:
                fetch_calls.append(queries)
                results: list[dict[str, object]] = []
                for q in queries:
                    pkg = q["package"]  # type: ignore[index]
                    name = str(pkg["name"]).lower()  # type: ignore[index]
                    if name == "fastapi":
                        results.append(
                            {
                                "vulns": [
                                    {
                                        "id": "CVE-2026-9999",
                                        "summary": "Critical issue in legacy fastapi",
                                        "database_specific": {"severity": "CRITICAL"},
                                        "affected": [{"ranges": [{"events": [{"fixed": "0.115.0"}]}]}],
                                    }
                                ]
                            }
                        )
                    elif name == "hyper":
                        results.append(
                            {
                                "vulns": [
                                    {
                                        "id": "RUSTSEC-2026-0001",
                                        "summary": "HTTP smuggling in hyper",
                                        "database_specific": {"severity": "HIGH"},
                                    }
                                ]
                            }
                        )
                    else:
                        results.append({"vulns": []})
                return {"results": results}

            cache_file = root / "osv_cache.json"
            opts = ScanOptions(live_vulns=True, osv_fetcher=fake_osv_fetcher, osv_cache_path=cache_file)
            report_first, _ = run_scan_pipeline(root, opts)

            maint6 = [f for f in report_first.pillars["maintainability"].findings if f.rule_id == "MAINT-006"]
            maint6_titles = " ".join(f.title.lower() for f in maint6)
            self.assertTrue(any(f.severity == Severity.HIGH and "generativeai" in f.title.lower() for f in maint6))
            self.assertIn("typing", maint6_titles)
            self.assertIn("utcnow", maint6_titles)
            self.assertIn("pydantic", maint6_titles)
            self.assertIn("on_event", maint6_titles)
            self.assertIn("var", maint6_titles)
            self.assertIn("json.parse", maint6_titles)

            sec5 = [f for f in report_first.pillars["security"].findings if f.rule_id == "SEC-005"]
            sec5_ids = {f.title.split(": ")[-1]: f.severity for f in sec5}
            self.assertEqual(sec5_ids.get("CVE-2026-9999"), Severity.CRITICAL)
            self.assertEqual(sec5_ids.get("RUSTSEC-2026-0001"), Severity.HIGH)
            self.assertEqual(len(fetch_calls), 1)
            self.assertTrue(cache_file.exists())

            report_cached, _ = run_scan_pipeline(root, opts)
            sec5_cached = [f for f in report_cached.pillars["security"].findings if f.rule_id == "SEC-005"]
            self.assertEqual(len(sec5_cached), 2)
            self.assertEqual(len(fetch_calls), 1)

    def test_scenario_13_technical_debt_sqale_and_git_churn_hotspots(self) -> None:
        """Escenario 13: Cuantificación de deuda SQALE, TDR%, rating A-E e interés por Git churn."""
        with tempfile.TemporaryDirectory() as git_tmp, tempfile.TemporaryDirectory() as nogit_tmp:
            git_root = Path(git_tmp)
            cold_code = textwrap.dedent(
                """\
                from typing import List

                def stable_sum(values: List[int]) -> int:
                    return sum(values)
                """
            )
            hot_code = textwrap.dedent(
                """\
                def complex_router(a: int, b: int, c: int, d: int, e: int, f: int) -> int:
                    total = 0
                    if a > 0:
                        if b > 0:
                            for i in range(a):
                                if i % 2 == 0 and c > 0:
                                    total += i
                                elif d > 0 or e > 0:
                                    total -= 1
                        elif f > 0:
                            while total < 10:
                                total += 1
                    try:
                        return total if total != 0 else 1
                    except:
                        return -1
                """
            )
            (git_root / "cold.py").write_text(cold_code, encoding="utf-8")
            (git_root / "hot.py").write_text(hot_code + "\n# rev 1\n", encoding="utf-8")

            def _git(*args: str) -> None:
                subprocess.run(["git", "-C", str(git_root), *args], check=True, capture_output=True)

            _git("init")
            _git("config", "user.email", "qeval@example.com")
            _git("config", "user.name", "QEval Test")
            _git("add", ".")
            _git("commit", "-m", "initial commit")

            for rev in (2, 3):
                (git_root / "hot.py").write_text(hot_code + f"\n# rev {rev}\n", encoding="utf-8")
                _git("add", "hot.py")
                _git("commit", "-m", f"churn hot {rev}")

            report, _ = run_scan_pipeline(git_root, ScanOptions(run_tests=False))
            debt = report.summary.technical_debt
            assert debt is not None
            self.assertTrue(debt.git_available)
            self.assertGreater(debt.total_minutes, 0)
            self.assertAlmostEqual(debt.total_hours, debt.total_minutes / 60.0, places=3)
            self.assertAlmostEqual(debt.total_days, debt.total_hours / 8.0, places=3)
            self.assertGreater(debt.tdr_percent, 0.0)
            self.assertIn(debt.sqale_rating, {"A", "B", "C", "D", "E"})

            hotspots_by_path = {item.file_path: item for item in debt.hotspots}
            self.assertIn("hot.py", hotspots_by_path)
            self.assertIn("cold.py", hotspots_by_path)
            self.assertGreaterEqual(hotspots_by_path["hot.py"].git_commits_180d, 3)
            self.assertEqual(hotspots_by_path["cold.py"].git_commits_180d, 1)
            self.assertGreater(
                hotspots_by_path["hot.py"].interest_score,
                hotspots_by_path["cold.py"].interest_score,
            )
            self.assertEqual(debt.hotspots[0].file_path, "hot.py")

            terminal_out = TerminalReporter(use_color=False).render(report)
            markdown_out = MarkdownReporter().render(report)
            self.assertIn("SQALE", terminal_out)
            self.assertIn("hot.py", terminal_out)
            self.assertIn("SQALE", markdown_out)
            self.assertIn("hot.py", markdown_out)

            nogit_root = Path(nogit_tmp)
            (nogit_root / "hot.py").write_text(hot_code, encoding="utf-8")
            nogit_report, _ = run_scan_pipeline(nogit_root, ScanOptions(run_tests=False))
            nogit_debt = nogit_report.summary.technical_debt
            assert nogit_debt is not None
            self.assertFalse(nogit_debt.git_available)
            self.assertGreater(nogit_debt.total_minutes, 0)
            self.assertTrue(all(h.git_commits_180d == 0 for h in nogit_debt.hotspots))


if __name__ == "__main__":
    unittest.main()
