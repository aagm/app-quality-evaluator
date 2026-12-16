"""Scan pipeline shared by `qeval scan` and `qeval check`: discovery, parsing, evaluation and scoring."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from qeval.ai.semantic_analyzer import AIAnalyzerError, AISemanticAnalyzer
from qeval.config import QEvalConfig, load_config
from qeval.evaluators import create_evaluators
from qeval.models import EvaluationReport, PillarRawResult
from qeval.parsers import build_project_context
from qeval.parsers.base import ProjectContext
from qeval.progress import report as report_progress
from qeval.scanner import scan_project
from qeval.scoring import build_evaluation_report


@dataclass
class ScanOptions:
    """Bundled configuration overrides for `run_scan_pipeline`."""

    config_path: Path | None = None
    selected_pillars: list[str] | None = None
    fail_under: float | None = None
    coverage_file: Path | None = None
    run_tests: bool = False
    enable_ai: bool = False
    ai_model: str | None = None
    ai_provider: str | None = None
    strict_tools: bool = False
    ai_client: object | None = None
    live_vulns: bool = False
    osv_fetcher: object | None = None
    osv_cache_path: Path | None = None
    config: QEvalConfig | None = None
    qevalignore_patterns: list[str] | None = None


def _run_optional_ai(
    context: ProjectContext,
    raw_results: dict[str, PillarRawResult],
    opts: ScanOptions,
    warnings: list[str],
) -> None:
    """Execute optional AI semantic analyzer when enabled."""
    ai_config = context.config.ai
    analyzer = AISemanticAnalyzer(ai_config.model, ai_config.provider)
    report_progress(f"Revisión semántica con {ai_config.provider} ({ai_config.model})…")
    if analyzer.deprecation_notice:
        warnings.append(analyzer.deprecation_notice)
    try:
        ai_findings = analyzer.analyze(context, raw_results, client=opts.ai_client)
        raw_results["complexity"].findings.extend(ai_findings)
    except AIAnalyzerError as exc:
        if opts.strict_tools:
            raise
        warnings.append(f"Análisis `--ai` omitido: {exc}")


def run_scan_pipeline(
    target_path: Path,
    options: ScanOptions | None = None,
) -> tuple[EvaluationReport, list[str]]:
    """Run scanning, parsing, evaluation, optional AI review, and scoring."""
    report, warnings, _ = run_scan_with_context(target_path, options)
    return report, warnings


def run_scan_with_context(
    target_path: Path,
    options: ScanOptions | None = None,
) -> tuple[EvaluationReport, list[str], ProjectContext]:
    """Run the scan pipeline and also return the parsed `ProjectContext`."""
    opts = options or ScanOptions()
    warnings: list[str] = []
    config = opts.config if opts.config is not None else load_config(target_path, config_path=opts.config_path)
    if opts.fail_under is not None:
        config.quality_gate.fail_under = opts.fail_under
    if opts.enable_ai:
        config.ai.enabled = True
    if opts.ai_model is not None:
        config.ai.model = opts.ai_model
    if opts.ai_provider is not None:
        config.ai.provider = opts.ai_provider

    report_progress(f"Buscando archivos en {target_path}…")
    scan_result = scan_project(
        target_path,
        exclude_patterns=config.exclude,
        allowed_languages=config.languages,
        qevalignore_patterns=opts.qevalignore_patterns,
        skip_generated=config.skip_generated,
    )
    n_files = len(scan_result.source_files) + len(scan_result.test_files)
    report_progress(f"Analizando {n_files} archivos de código y tests…")
    context = build_project_context(scan_result, config)
    evaluators = create_evaluators(
        selected_pillars=opts.selected_pillars,
        coverage_file=opts.coverage_file,
        run_tests=opts.run_tests,
        strict_tools=opts.strict_tools,
        live_vulns=opts.live_vulns,
        osv_fetcher=opts.osv_fetcher,
        osv_cache_path=opts.osv_cache_path,
    )
    raw_results: dict[str, PillarRawResult] = {}
    for name, evaluator in evaluators.items():
        report_progress(f"Evaluando {name}…")
        raw_results[name] = evaluator.evaluate(context)

    if config.ai.enabled and "complexity" in raw_results:
        _run_optional_ai(context, raw_results, opts, warnings)

    return build_evaluation_report(context, raw_results), warnings, context
