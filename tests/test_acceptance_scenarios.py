"""End-to-end acceptance tests verifying Scenarios 1 through 6 from SPEC.md."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from qeval.cli import ScanOptions, main, run_scan_pipeline
from qeval.models import Severity


def _write_files(root: Path, files: dict[str, str]) -> None:
    """Create a synthetic repository layout under `root`."""
    for rel_path, content in files.items():
        full = root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")


class AcceptanceScenariosTestCase(unittest.TestCase):
    """Validates all 6 Given/When/Then scenarios defined in SPEC.md."""

    def test_scenario_1_overengineering_and_circular_dependencies(self) -> None:
        """Detect OVER-001 (1-impl ABC), OVER-002 (pass-through & deep inheritance), ARCH-002 (cycle)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "a.py": "import b\n\ndef ping() -> int:\n    return b.pong()\n",
                    "b.py": "import a\n\ndef pong() -> int:\n    return 1\n",
                    "repo.py": (
                        "from abc import ABC, abstractmethod\n\n"
                        "class AbstractRepo(ABC):\n"
                        "    @abstractmethod\n"
                        "    def get(self, item_id: int) -> str:\n"
                        "        pass\n\n"
                        "class PostgresRepo(AbstractRepo):\n"
                        "    def get(self, item_id: int) -> str:\n"
                        "        return str(item_id)\n"
                    ),
                    "wrapper.py": (
                        "class UserServiceWrapper:\n"
                        "    def __init__(self, svc):\n"
                        "        self._svc = svc\n\n"
                        "    def create(self, name: str) -> str:\n"
                        "        return self._svc.create(name)\n\n"
                        "    def fetch(self, uid: int) -> str:\n"
                        "        return self._svc.fetch(uid)\n\n"
                        "    def update(self, uid: int, name: str) -> None:\n"
                        "        return self._svc.update(uid, name)\n\n"
                        "    def delete(self, uid: int) -> None:\n"
                        "        return self._svc.delete(uid)\n"
                    ),
                    "hierarchy.py": (
                        "class BaseLevel:\n    pass\n"
                        "class LevelTwo(BaseLevel):\n    pass\n"
                        "class LevelThree(LevelTwo):\n    pass\n"
                        "class LevelFour(LevelThree):\n    pass\n"
                    ),
                },
            )

            report, _ = run_scan_pipeline(root)
            comp = report.pillars["complexity"]
            findings = comp.findings

            over1 = [f for f in findings if f.rule_id == "OVER-001"]
            self.assertTrue(over1)
            self.assertEqual(over1[0].measured_value, 1)
            self.assertIn("AbstractRepo", over1[0].message)

            over2_pass = [f for f in findings if f.rule_id == "OVER-002" and "Pass-Through" in f.title]
            self.assertTrue(over2_pass)
            self.assertIn("UserServiceWrapper", over2_pass[0].message)

            over2_dit = [f for f in findings if f.rule_id == "OVER-002" and "herencia" in f.title.lower()]
            self.assertTrue(over2_dit)
            self.assertEqual(over2_dit[0].measured_value, 4)

            self.assertIsNotNone(comp.dependency_graph)
            self.assertIn(["a.py", "b.py"], comp.dependency_graph.circular_cycles)
            self.assertTrue(any(f.rule_id == "ARCH-002" for f in findings))

    def test_scenario_2_architectural_hub_module(self) -> None:
        """Detect ARCH-001 Hub / God Module with high Ca, Ce and instability index."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files: dict[str, str] = {}
            for idx in range(15):
                files[f"consumers/c_{idx}.py"] = "from core import utils\n\ndef run() -> int:\n    return utils.helper()\n"
            for idx in range(14):
                files[f"deps/d_{idx}.py"] = "def val() -> int:\n    return 1\n"

            dep_imports = "\n".join(f"from deps import d_{idx}" for idx in range(14))
            files["core/utils.py"] = f"{dep_imports}\n\ndef helper() -> int:\n    return d_0.val()\n"
            _write_files(root, files)

            report, _ = run_scan_pipeline(root)
            graph = report.pillars["complexity"].dependency_graph
            self.assertIsNotNone(graph)
            hubs = {h.module: h for h in graph.hub_modules}
            self.assertIn("core/utils.py", hubs)
            hub = hubs["core/utils.py"]
            self.assertEqual(hub.ca, 15)
            self.assertEqual(hub.ce, 14)
            self.assertAlmostEqual(hub.instability, 14 / 29, places=2)
            self.assertTrue(
                any(
                    f.rule_id == "ARCH-001" and f.severity == Severity.HIGH
                    for f in report.pillars["complexity"].findings
                )
            )

    def test_scenario_3_static_vs_execution_coverage(self) -> None:
        """Verify static_heuristic cap (<=75) and TEST-003 ghost test vs coverage.xml execution_report."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_lines = "\n".join(
                f"def fn_{i}(x: int) -> int:\n    \"\"\"Return incremented x.\"\"\"\n    return x + {i}\n"
                for i in range(15)
            )
            test_lines = "\n".join(
                f"def test_ok_{i}() -> None:\n    assert {i} + 1 == {i + 1}\n"
                for i in range(10)
            )
            ghost_test = "def test_ghost() -> None:\n    x = 1 + 2\n"
            _write_files(
                root,
                {
                    "app/calc.py": src_lines,
                    "tests/test_calc.py": test_lines + "\n" + ghost_test,
                },
            )

            report_static, _ = run_scan_pipeline(root)
            tests_pillar = report_static.pillars["tests"]
            self.assertEqual(tests_pillar.coverage_mode, "static_heuristic")
            self.assertLessEqual(tests_pillar.score, 75.0)
            self.assertTrue(any(f.rule_id == "TEST-003" for f in tests_pillar.findings))
            self.assertTrue(any(f.rule_id == "TEST-002" and f.severity == Severity.INFO for f in tests_pillar.findings))

            _write_files(
                root,
                {
                    "coverage.xml": (
                        '<?xml version="1.0" ?>\n<coverage line-rate="0.88" branch-rate="0.80">'
                        '<packages><package name="app"><classes>'
                        '<class name="calc.py" filename="app/calc.py" line-rate="0.88"/>'
                        "</classes></package></packages></coverage>\n"
                    )
                },
            )
            report_exec, _ = run_scan_pipeline(root)
            exec_pillar = report_exec.pillars["tests"]
            self.assertEqual(exec_pillar.coverage_mode, "execution_report")
            self.assertGreater(exec_pillar.score, 75.0)
            test1_metric = next(m for m in exec_pillar.metrics if m.id == "TEST-001")
            self.assertEqual(test1_metric.value, 88.0)

    def test_scenario_4_security_hard_blocker_and_inline_ignore(self) -> None:
        """Verify SEC-001 CRITICAL triggers exit code 1 and `# qeval:ignore SEC-001` passes with 0."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
            _write_files(
                root,
                {
                    "src/config.py": f'"""App config."""\n\nAWS_KEY = "{fake_aws}"\n',
                    "tests/test_config.py": "def test_cfg() -> None:\n    assert 1 == 1\n",
                    "coverage.xml": '<coverage line-rate="0.95"></coverage>\n',
                },
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                exit_fail = main(["scan", str(root), "--fail-under", "70", "--format", "json"])
            self.assertEqual(exit_fail, 1)

            report_fail, _ = run_scan_pipeline(root, ScanOptions(fail_under=70.0))
            self.assertFalse(report_fail.summary.quality_gate_passed)
            self.assertTrue(
                any(
                    f.rule_id == "SEC-001" and f.severity == Severity.CRITICAL
                    for f in report_fail.pillars["security"].findings
                )
            )

            _write_files(root, {"src/config.py": f'"""App config."""\n\nAWS_KEY = "{fake_aws}"  # qeval:ignore SEC-001\n'})
            with redirect_stdout(io.StringIO()):
                exit_pass = main(["scan", str(root), "--fail-under", "70", "--format", "json"])
            self.assertEqual(exit_pass, 0)

    def test_scenario_5_optional_ai_analyzer_and_offline_default(self) -> None:
        """Verify `--ai` adds OVER-AI findings from Gemini and default mode never calls external network."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "app/factory.py": (
                        '"""Config factory."""\n\n'
                        "class ConfigFactory:\n"
                        '    """Unnecessary factory."""\n\n'
                        "    def build(self) -> dict[str, str]:\n"
                        '        """Build config."""\n'
                        '        return {"env": "prod"}\n'
                    ),
                },
            )

            report_no_ai, _ = run_scan_pipeline(root, ScanOptions(enable_ai=False))
            self.assertFalse(any(f.source == "ai" for f in report_no_ai.pillars["complexity"].findings))

            captured_calls: list[dict[str, str]] = []

            class FakeInteractions:
                def create(self, model: str, input: str) -> SimpleNamespace:  # noqa: A002
                    captured_calls.append({"model": model, "input": input})
                    payload = json.dumps(
                        [
                            {
                                "rule_id": "OVER-AI",
                                "severity": "MEDIUM",
                                "title": "Factory innecesario para objeto simple",
                                "message": "ConfigFactory envuelve un diccionario estático sin variantes.",
                                "file_path": "app/factory.py",
                                "line_start": 3,
                                "line_end": 8,
                                "recommendation": "Devuelve el diccionario o dataclass directamente.",
                            }
                        ]
                    )
                    return SimpleNamespace(output_text=payload)

            fake_client = SimpleNamespace(interactions=FakeInteractions())
            report_ai, warnings = run_scan_pipeline(
                root,
                ScanOptions(enable_ai=True, ai_model="gemini-2.5-flash", ai_client=fake_client),
            )

            self.assertEqual(len(captured_calls), 1)
            self.assertEqual(captured_calls[0]["model"], "gemini-4-hydrogen")
            self.assertTrue(any("deprecado" in w for w in warnings))
            ai_findings = [f for f in report_ai.pillars["complexity"].findings if f.rule_id == "OVER-AI"]
            self.assertEqual(len(ai_findings), 1)
            self.assertEqual(ai_findings[0].source, "ai")

    def test_scenario_6_multilanguage_python_and_typescript(self) -> None:
        """Verify unified analysis across Python backend and TypeScript frontend."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "backend/runner.py": (
                        '"""Backend runner."""\n\n'
                        "def run_dynamic(expr: str) -> object:\n"
                        '    """Execute expression."""\n'
                        "    return eval(expr)\n"
                    ),
                    "frontend/render.ts": (
                        "export interface Renderer {\n"
                        "  draw(el: HTMLElement, data: any): void;\n"
                        "}\n\n"
                        "export function renderUnsafe(el: HTMLElement, html: string): void {\n"
                        "  el.innerHTML = html;\n"
                        "}\n"
                    ),
                },
            )

            report, _ = run_scan_pipeline(root)
            self.assertEqual(set(report.project.languages), {"python", "typescript"})
            sec_findings = report.pillars["security"].findings
            self.assertTrue(any(f.file_path == "backend/runner.py" and f.rule_id == "SEC-002" for f in sec_findings))
            self.assertTrue(any(f.file_path == "frontend/render.ts" and f.rule_id == "SEC-002" for f in sec_findings))
            maint_findings = report.pillars["maintainability"].findings
            self.assertTrue(any(f.file_path == "frontend/render.ts" and f.rule_id == "MAINT-004" for f in maint_findings))


if __name__ == "__main__":
    unittest.main()
