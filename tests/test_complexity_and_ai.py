"""Unit tests for architecture graph helpers, complexity rules, AI payload, and security rules."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from qeval.ai.semantic_analyzer import AIAnalyzerError, AISemanticAnalyzer, build_semantic_summary_payload
from qeval.cli import ScanOptions, run_scan_pipeline
from qeval.evaluators.architecture import count_production_dependencies, find_tarjan_sccs
from qeval.evaluators.security_rules import shannon_entropy
from qeval.models import PillarRawResult


class ComplexityAndAiTestCase(unittest.TestCase):
    """Covers Tarjan SCC, fragmentation `OVER-003`, SDP `ARCH-001`, entropy, and AI analyzer."""

    def test_tarjan_scc_and_dependency_counting(self) -> None:
        """Verify Tarjan detects multiple disjoint cycles and dependency counters parse manifests."""
        adj = {
            "a.py": {"b.py"},
            "b.py": {"a.py"},
            "c.py": {"d.py"},
            "d.py": {"e.py"},
            "e.py": {"c.py"},
            "leaf.py": set(),
        }
        sccs = find_tarjan_sccs(adj)
        self.assertEqual(sccs, [["a.py", "b.py"], ["c.py", "d.py", "e.py"]])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"dependencies": {"react": "^18.0.0", "zod": "^3.0.0"}}', encoding="utf-8")
            (root / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["typer>=0.12"]\n', encoding="utf-8")
            from qeval.scanner import scan_project

            scan = scan_project(root)
            self.assertEqual(count_production_dependencies(scan.config_files), 3)

    def test_over003_microfile_fragmentation_and_comp_rules(self) -> None:
        """Verify OVER-003 flags projects dominated by micro-files and COMP-002 flags long params."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx in range(6):
                (root / f"m_{idx}.py").write_text("import os\nimport sys\nX = 1\n", encoding="utf-8")
            (root / "big.py").write_text(
                '"""Big."""\n\n'
                "def many_params(a: int, b: int, c: int, d: int, e: int, f: int) -> int:\n"
                '    """Too many args."""\n'
                "    if a > 0:\n        if b > 0:\n            if c > 0:\n                if d > 0:\n"
                "                    return a + b + c + d + e + f\n"
                "    return 0\n",
                encoding="utf-8",
            )

            report, _ = run_scan_pipeline(root)
            comp_findings = report.pillars["complexity"].findings
            self.assertTrue(any(f.rule_id == "OVER-003" for f in comp_findings))
            self.assertTrue(any(f.rule_id == "COMP-002" for f in comp_findings))

    def test_shannon_entropy_and_ai_payload_error_handling(self) -> None:
        """Verify Shannon entropy separates random secrets from low-entropy placeholders and AI errors."""
        self.assertGreater(shannon_entropy("aB9$kL2mP8qR5tW1zX4yV"), 3.8)
        self.assertLess(shannon_entropy("aaaaaaaaaaaaaaaaaaaa"), 1.0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "svc.py").write_text('"""Service."""\n\ndef work(x: int) -> int:\n    return x\n', encoding="utf-8")
            from qeval.config import load_config
            from qeval.parsers import build_project_context
            from qeval.scanner import scan_project

            ctx = build_project_context(scan_project(root), load_config(root))
            payload = build_semantic_summary_payload(ctx, {"complexity": PillarRawResult(pillar="complexity")})
            self.assertEqual(payload["languages"], ["python"])
            self.assertEqual(len(payload["hotspots"]), 1)

            analyzer = AISemanticAnalyzer("gemini-4-hydrogen")

            class FailingClient:
                class interactions:
                    @staticmethod
                    def create(**_: object) -> None:
                        raise RuntimeError("API unavailable")

            with self.assertRaises(AIAnalyzerError):
                analyzer.analyze(ctx, {}, client=FailingClient())

            report, warnings = run_scan_pipeline(
                root,
                ScanOptions(enable_ai=True, ai_client=FailingClient(), strict_tools=False),
            )
            self.assertTrue(any("omitido" in w for w in warnings))
            self.assertIn("complexity", report.pillars)


if __name__ == "__main__":
    unittest.main()
