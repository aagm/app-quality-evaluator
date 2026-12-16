"""Evaluator registry and rule catalog exports."""

from __future__ import annotations

from pathlib import Path

from qeval.evaluators.base import RULES_CATALOG, BaseEvaluator, RuleSpec
from qeval.evaluators.complexity import ComplexityArchitectureEvaluator
from qeval.evaluators.maintainability import MaintainabilityEvaluator
from qeval.evaluators.security import SecurityEvaluator
from qeval.evaluators.tests_coverage import TestCoverageEvaluator, ToolExecutionError


def create_evaluators(
    selected_pillars: list[str] | None = None,
    coverage_file: Path | None = None,
    run_tests: bool = False,
    strict_tools: bool = False,
    live_vulns: bool = False,
    osv_fetcher: object | None = None,
    osv_cache_path: Path | None = None,
) -> dict[str, BaseEvaluator]:
    """Instantiate configured pillar evaluators filtered by `selected_pillars`."""
    all_evaluators: dict[str, BaseEvaluator] = {
        "maintainability": MaintainabilityEvaluator(),
        "complexity": ComplexityArchitectureEvaluator(),
        "tests": TestCoverageEvaluator(
            coverage_file=coverage_file,
            run_tests=run_tests,
            strict_tools=strict_tools,
        ),
        "security": SecurityEvaluator(
            strict_tools=strict_tools,
            live_vulns=live_vulns,
            osv_fetcher=osv_fetcher,
            osv_cache_path=osv_cache_path,
        ),
    }
    if not selected_pillars:
        return all_evaluators
    return {
        pillar: evaluator
        for pillar, evaluator in all_evaluators.items()
        if pillar in selected_pillars
    }


__all__ = [
    "RULES_CATALOG",
    "BaseEvaluator",
    "ComplexityArchitectureEvaluator",
    "MaintainabilityEvaluator",
    "RuleSpec",
    "SecurityEvaluator",
    "TestCoverageEvaluator",
    "ToolExecutionError",
    "create_evaluators",
]
