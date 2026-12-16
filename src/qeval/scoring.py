"""Scoring engine, grade assignment, and Quality Gate verdict calculation."""

from __future__ import annotations

from qeval.config import QEvalConfig
from qeval.debt import compute_technical_debt
from qeval.models import (
    EvaluationReport,
    Finding,
    PillarRawResult,
    PillarResult,
    ProjectMetadata,
    ReportSummary,
    SEVERITY_ORDER,
    Severity,
)
from qeval.parsers.base import ProjectContext

TESTS_STATIC_CAP = 75.0


def compute_grade(score: float) -> str:
    """Map numeric global score `[0, 100]` to letter grade `A`..`F`."""
    if score >= 90.0:
        return "A"
    if score >= 80.0:
        return "B"
    if score >= 65.0:
        return "C"
    if score >= 50.0:
        return "D"
    return "F"


def compute_finding_penalty(findings: list[Finding], total_sloc: int, is_security: bool = False) -> float:
    """Compute density-adjusted finding penalty according to SPEC Section 4.1."""
    kloc = max(0.5, total_sloc / 1000.0)
    n_crit = sum(1 for f in findings if f.severity == Severity.CRITICAL)
    n_high = sum(1 for f in findings if f.severity == Severity.HIGH)
    n_med = sum(1 for f in findings if f.severity == Severity.MEDIUM)
    n_low = sum(1 for f in findings if f.severity == Severity.LOW)

    crit_weight = 30.0 if is_security else 25.0
    non_crit = (10.0 * n_high + 4.0 * n_med + 1.0 * n_low) / (kloc ** 0.7)
    return min(100.0, crit_weight * n_crit + non_crit)


def score_pillar(raw: PillarRawResult, weight: float, total_sloc: int) -> PillarResult:
    """Compute final `[0, 100]` score for a single pillar."""
    is_security = raw.pillar == "security"
    penalty = compute_finding_penalty(raw.findings, total_sloc, is_security=is_security)

    if is_security or not raw.metric_scores:
        score = max(0.0, min(100.0, 100.0 - penalty))
    else:
        s_metrics = sum(raw.metric_scores) / len(raw.metric_scores)
        score = max(0.0, min(100.0, 0.6 * s_metrics + 0.4 * (100.0 - penalty)))

    if raw.pillar == "tests" and raw.coverage_mode == "static_heuristic":
        score = min(score, TESTS_STATIC_CAP)

    ordered_findings = sorted(
        raw.findings,
        key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.file_path, f.line_start),
    )
    return PillarResult(
        score=round(score, 2),
        weight=weight,
        metrics=raw.metrics,
        findings=ordered_findings,
        coverage_mode=raw.coverage_mode,
        dependency_graph=raw.dependency_graph,
    )


def _compute_language_breakdown(context: ProjectContext) -> dict[str, float]:
    """Compute percentage SLOC distribution per detected language."""
    sloc_by_lang: dict[str, int] = {}
    for mod in context.source_modules:
        sloc_by_lang[mod.language] = sloc_by_lang.get(mod.language, 0) + max(1, mod.sloc)
    total = sum(sloc_by_lang.values())
    if total == 0:
        return {}
    return {
        lang: round((count / total) * 100.0, 1)
        for lang, count in sorted(sloc_by_lang.items(), key=lambda x: (-x[1], x[0]))
    }


def _normalized_weights(config: QEvalConfig, active_pillars: list[str]) -> dict[str, float]:
    """Re-normalize configured pillar weights so active pillars sum to `1.0`."""
    raw_weights = {p: config.weights.get(p, 0.25) for p in active_pillars}
    total = sum(raw_weights.values())
    if total <= 0:
        equal = 1.0 / max(1, len(active_pillars))
        return {p: equal for p in active_pillars}
    return {p: w / total for p, w in raw_weights.items()}


def _count_severities(scored_pillars: dict[str, PillarResult]) -> dict[str, int]:
    """Count findings across all pillars grouped by severity."""
    counts: dict[str, int] = {sev.value: 0 for sev in Severity}
    for res in scored_pillars.values():
        for finding in res.findings:
            key = finding.severity.value
            counts[key] = counts.get(key, 0) + 1
    return counts


def _critical_security_blocker(config: QEvalConfig, scored_pillars: dict[str, PillarResult]) -> str | None:
    """Return Hard Blocker message if a critical security finding is present."""
    if not config.quality_gate.fail_on_critical_security or "security" not in scored_pillars:
        return None
    sec_crit = [
        f
        for f in scored_pillars["security"].findings
        if f.severity == Severity.CRITICAL and f.rule_id in ("SEC-001", "SEC-002")
    ]
    if not sec_crit:
        return None
    return f"Hard Blocker de Seguridad: {len(sec_crit)} hallazgo(s) CRITICAL ({sec_crit[0].rule_id})."


def _blocking_rule_failure(config: QEvalConfig, findings: list[Finding]) -> str | None:
    """Return a gate failure when a configured blocking rule fires at HIGH or above."""
    blocking = set(config.quality_gate.blocking_rules)
    hits = [
        f for f in findings
        if f.rule_id in blocking and SEVERITY_ORDER.get(f.severity, 9) <= SEVERITY_ORDER[Severity.HIGH]
    ]
    if not hits:
        return None
    rules = ", ".join(sorted({f.rule_id for f in hits}))
    return f"Bloqueante: {len(hits)} hallazgo(s) de reglas bloqueantes ({rules}), p. ej. {hits[0].file_path}:{hits[0].line_start}."


def _any_critical_failure(config: QEvalConfig, findings: list[Finding]) -> str | None:
    """Return a gate failure for CRITICAL findings not already covered by other blockers."""
    gate = config.quality_gate
    if not gate.fail_on_any_critical:
        return None
    covered = set(gate.blocking_rules)
    if gate.fail_on_critical_security:
        covered |= {"SEC-001", "SEC-002"}
    crit = [f for f in findings if f.severity == Severity.CRITICAL and f.rule_id not in covered]
    if not crit:
        return None
    rules = ", ".join(sorted({f.rule_id for f in crit}))
    return f"Bloqueante: {len(crit)} hallazgo(s) CRITICAL ({rules}), p. ej. {crit[0].file_path}:{crit[0].line_start}; el promedio no los compensa."


def _hard_blockers(config: QEvalConfig, scored_pillars: dict[str, PillarResult]) -> list[str]:
    """Collect every non-score gate failure (security, blocking rules, any CRITICAL)."""
    findings = [f for res in scored_pillars.values() for f in res.findings]
    candidates = (
        _critical_security_blocker(config, scored_pillars),
        _blocking_rule_failure(config, findings),
        _any_critical_failure(config, findings),
    )
    return [msg for msg in candidates if msg is not None]


def summarize_suppressions(context: ProjectContext) -> dict[str, object]:
    """Summarize findings hidden by inline `qeval:ignore` directives or `[scan].ignore_rules`."""
    by_rule: dict[str, int] = {}
    by_source = {"inline": 0, "config": 0}
    for source, finding in context.suppressed_findings:
        by_source[source] = by_source.get(source, 0) + 1
        by_rule[finding.rule_id] = by_rule.get(finding.rule_id, 0) + 1
    return {"total": sum(by_source.values()), **by_source, "by_rule": dict(sorted(by_rule.items()))}


def _format_threshold_comparison(actual: float, threshold: float) -> str:
    """Format `actual < threshold` with two decimals when values differ by less than 0.1."""
    decimals = 2 if abs(actual - threshold) < 0.1 else 1
    return f"{actual:.{decimals}f} < {threshold:.{decimals}f}"


def _evaluate_quality_gate(
    config: QEvalConfig,
    global_score: float,
    scored_pillars: dict[str, PillarResult],
) -> list[str]:
    """Return list of human-readable Quality Gate failure reasons."""
    failures: list[str] = []
    if global_score < config.quality_gate.fail_under:
        comp = _format_threshold_comparison(global_score, config.quality_gate.fail_under)
        failures.append(f"Global Quality Score ({comp} umbral mínimo).")
    for pillar_name, min_score in config.quality_gate.min_pillar_scores.items():
        pillar_res = scored_pillars.get(pillar_name)
        if pillar_res is not None and pillar_res.score < min_score:
            comp = _format_threshold_comparison(pillar_res.score, min_score)
            failures.append(f"Pilar '{pillar_name}' ({comp} mínimo).")
    failures.extend(_hard_blockers(config, scored_pillars))
    return failures


def _score_all_pillars(
    context: ProjectContext,
    raw_results: dict[str, PillarRawResult],
    weights: dict[str, float],
    total_sloc: int,
) -> tuple[dict[str, PillarResult], float, str, list[str]]:
    """Score pillars, compute global score/grade, and evaluate Quality Gates."""
    config = context.config
    is_empty = len(context.scan_result.source_files) == 0 and total_sloc == 0
    if is_empty:
        scored = {
            name: PillarResult(
                score=0.0,
                weight=weights[name],
                metrics=raw.metrics,
                findings=raw.findings,
                coverage_mode=raw.coverage_mode,
                dependency_graph=raw.dependency_graph,
            )
            for name, raw in raw_results.items()
        }
        return scored, 0.0, "N/A", _hard_blockers(config, scored)

    scored = {
        name: score_pillar(raw, weights[name], total_sloc)
        for name, raw in raw_results.items()
    }
    global_score = round(sum(res.score * weights[name] for name, res in scored.items()), 2)
    grade = compute_grade(global_score)
    gate_failures = _evaluate_quality_gate(config, global_score, scored)
    return scored, global_score, grade, gate_failures


def build_evaluation_report(
    context: ProjectContext,
    raw_results: dict[str, PillarRawResult],
) -> EvaluationReport:
    """Aggregate raw pillar outputs into a scored `EvaluationReport` and evaluate Quality Gates."""
    config = context.config
    total_sloc = sum(m.sloc for m in context.source_modules)
    test_sloc = sum(m.sloc for m in context.test_modules)
    weights = _normalized_weights(config, list(raw_results.keys()))
    scored_pillars, global_score, grade, gate_failures = _score_all_pillars(
        context, raw_results, weights, total_sloc
    )

    metadata = ProjectMetadata(
        name=config.project_name,
        root_path=str(context.root_path),
        languages=context.scan_result.detected_languages,
        language_breakdown=_compute_language_breakdown(context),
        files_scanned={
            "source": len(context.scan_result.source_files),
            "test": len(context.scan_result.test_files),
            "config": len(context.scan_result.config_files),
            "generated": len(context.scan_result.generated_files),
        },
        total_sloc=total_sloc,
        test_sloc=test_sloc,
    )
    technical_debt = compute_technical_debt(context.root_path, scored_pillars, total_sloc)
    summary = ReportSummary(
        global_score=global_score,
        grade=grade,
        quality_gate_passed=len(gate_failures) == 0,
        gate_failures=gate_failures,
        counts_by_severity=_count_severities(scored_pillars),
        technical_debt=technical_debt,
        suppressed=summarize_suppressions(context),
    )
    return EvaluationReport(project=metadata, summary=summary, pillars=scored_pillars)
