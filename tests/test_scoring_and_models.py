"""Unit tests for scoring, models, config generation, and quality gates."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from qeval.config import ConfigError, QEvalConfig, generate_default_config_toml, load_config, normalize_ai_model
from qeval.models import (
    DependencyGraphSummary,
    EvaluationReport,
    Finding,
    HubModuleInfo,
    MetricValue,
    PillarRawResult,
    Severity,
)
from qeval.parsers import build_project_context
from qeval.scanner import scan_project
from qeval.scoring import build_evaluation_report, compute_finding_penalty, compute_grade, score_pillar


class ScoringAndModelsTestCase(unittest.TestCase):
    """Covers scoring formulas, quality gates, model serialization, and config helpers."""

    def test_grade_assignment_boundaries(self) -> None:
        """Verify grade thresholds across A, B, C, D, and F."""
        self.assertEqual(compute_grade(95.0), "A")
        self.assertEqual(compute_grade(90.0), "A")
        self.assertEqual(compute_grade(85.0), "B")
        self.assertEqual(compute_grade(70.0), "C")
        self.assertEqual(compute_grade(55.0), "D")
        self.assertEqual(compute_grade(40.0), "F")

    def test_finding_penalty_and_security_critical_deduction(self) -> None:
        """Verify critical security findings deduct >=30 points and non-critical scale with KLOC."""
        crit = Finding(
            rule_id="SEC-001",
            pillar="security",
            severity=Severity.CRITICAL,
            title="Key",
            message="Exposed key",
            file_path="app.py",
            line_start=1,
            line_end=1,
        )
        raw_sec = PillarRawResult(pillar="security", findings=[crit])
        scored_sec = score_pillar(raw_sec, weight=0.25, total_sloc=5000)
        self.assertLessEqual(scored_sec.score, 70.0)
        self.assertEqual(compute_finding_penalty([crit], 1000, is_security=False), 25.0)

    def test_tests_static_heuristic_cap_at_75(self) -> None:
        """Verify static heuristic test scoring is capped at 75.0."""
        raw_tests = PillarRawResult(
            pillar="tests",
            metric_scores=[100.0, 100.0],
            coverage_mode="static_heuristic",
        )
        scored = score_pillar(raw_tests, weight=0.20, total_sloc=1000)
        self.assertEqual(scored.score, 75.0)

    def test_model_serialization_and_quality_gate_min_pillar(self) -> None:
        """Verify JSON serialization contract and min_pillar_scores gate enforcement."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text('"""Mod."""\n\ndef ok() -> int:\n    return 1\n', encoding="utf-8")
            cfg = QEvalConfig(project_name="sample")
            cfg.quality_gate.min_pillar_scores = {"tests": 80.0}
            ctx = build_project_context(scan_project(root), cfg)
            raw_results = {
                "maintainability": PillarRawResult(pillar="maintainability", metric_scores=[95.0]),
                "complexity": PillarRawResult(
                    pillar="complexity",
                    metric_scores=[95.0],
                    dependency_graph=DependencyGraphSummary(
                        total_modules=1,
                        total_edges=0,
                        hub_modules=[HubModuleInfo("mod.py", 1, 1, 0.5)],
                    ),
                ),
                "tests": PillarRawResult(
                    pillar="tests",
                    metric_scores=[90.0],
                    coverage_mode="static_heuristic",
                    metrics=[MetricValue("TEST-002", "Ratio", 0.5, "ratio", "PASS")],
                ),
                "security": PillarRawResult(pillar="security"),
            }
            report: EvaluationReport = build_evaluation_report(ctx, raw_results)
            self.assertFalse(report.summary.quality_gate_passed)
            self.assertTrue(any("tests" in msg for msg in report.summary.gate_failures))

            parsed = json.loads(report.to_json())
            self.assertEqual(parsed["schema_version"], "1.0.0")
            self.assertEqual(parsed["project"]["name"], "sample")
            self.assertEqual(report.model_dump()["summary"]["grade"], report.summary.grade)

    def test_normalize_ai_model_and_config_errors(self) -> None:
        """Verify deprecated Gemini models map to gemini-4-hydrogen and missing explicit config raises."""
        model, notice = normalize_ai_model("gemini-2.0-flash")
        self.assertEqual(model, "gemini-4-hydrogen")
        self.assertIsNotNone(notice)

        current, notice_none = normalize_ai_model("gemini-4-carbon")
        self.assertEqual(current, "gemini-4-carbon")
        self.assertIsNone(notice_none)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ConfigError):
                load_config(root, config_path=root / "missing.toml")
            toml_text = generate_default_config_toml(root, ["python"])
            self.assertIn("gemini-4-hydrogen", toml_text)

    def test_empty_project_renders_na_grade_and_status(self) -> None:
        """Verify directories with 0 source files and 0 SLOC receive grade N/A without failing."""
        from qeval.cli import run_scan_pipeline
        from qeval.reporters import get_reporter

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes.md").write_text("# Only docs\n", encoding="utf-8")
            report, _ = run_scan_pipeline(root)
            self.assertEqual(report.summary.grade, "N/A")
            self.assertEqual(report.summary.global_score, 0.0)
            self.assertTrue(report.summary.quality_gate_passed)
            self.assertEqual(report.pillars["tests"].findings, [])
            rendered = get_reporter("terminal").render(report)
            self.assertIn("[ Grado: N/A ]", rendered)
            self.assertIn("N/A", rendered)


if __name__ == "__main__":
    unittest.main()
