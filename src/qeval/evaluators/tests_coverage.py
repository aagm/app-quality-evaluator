"""Evaluator for Pillar 3: Test Coverage and Test Quality (`TEST-001` through `TEST-003`)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from qeval.config import TestRunConfig
from qeval.evaluators.agent_rules import evaluate_mocked_subjects
from qeval.evaluators.base import BaseEvaluator, clamp_metric_score
from qeval.evaluators.coverage_parsers import (
    CoverageReportData,
    ToolExecutionError,
    load_coverage_report,
    run_project_tests,
)
from qeval.evaluators.tests_pyramid import evaluate_test_pyramid
from qeval.models import Finding, MetricValue, PillarRawResult, Severity
from qeval.parsers.base import ParsedFunction, ParsedModule, ProjectContext


_WORD_RE = re.compile(r"\w+")
_PLAIN_WORD_RE = re.compile(r"\w+\Z")
_WORD_CHAR_RE = re.compile(r"\w")


@dataclass
class _TestCorpus:
    """Test file names and contents, indexed once so each module lookup is cheap."""

    stems: set[str]
    words: set[str]
    joined: str

    @classmethod
    def build(cls, test_modules: list[ParsedModule]) -> "_TestCorpus":
        """Index test stems and the words of every test file."""
        contents = [t.file.content for t in test_modules]
        words: set[str] = set()
        for content in contents:
            words.update(_WORD_RE.findall(content))
        return cls(
            stems={Path(t.rel_path).stem.lower() for t in test_modules},
            words=words,
            joined="\n".join(contents),
        )


def _is_module_tested(mod: ParsedModule, corpus: _TestCorpus) -> bool:
    """Return True if a source module matches a test filename convention or is referenced in tests."""
    stem = Path(mod.rel_path).stem.lower()
    candidates = {f"test_{stem}", f"{stem}_test", f"{stem}.test", f"{stem}.spec"}
    if corpus.stems & candidates:
        return True
    if _PLAIN_WORD_RE.match(stem):
        return stem in corpus.words  # same result as searching `\bstem\b` in every test file
    return _contains_bounded(corpus.joined, stem)


def _is_boundary(text: str, pos: int) -> bool:
    """Same rule as regex `\\b`: a word character on exactly one side of `pos`."""
    before = pos > 0 and _WORD_CHAR_RE.match(text, pos - 1) is not None
    after = pos < len(text) and _WORD_CHAR_RE.match(text, pos) is not None
    return before != after


def _contains_bounded(text: str, needle: str) -> bool:
    """Equivalent to `re.search(rf"\\b{re.escape(needle)}\\b", text)`, using fast substring search."""
    start = text.find(needle)
    while start != -1:
        if _is_boundary(text, start) and _is_boundary(text, start + len(needle)):
            return True
        start = text.find(needle, start + 1)
    return False


def _compute_module_test_mapping(
    source_modules: list[ParsedModule],
    test_modules: list[ParsedModule],
) -> float:
    """Estimate percentage of source modules paired with at least one test file."""
    eligible = [m for m in source_modules if Path(m.rel_path).name not in ("__init__.py", "index.ts", "index.js")]
    if not eligible:
        return 100.0 if test_modules else 0.0
    if not test_modules:
        return 0.0
    corpus = _TestCorpus.build(test_modules)
    covered = sum(1 for mod in eligible if _is_module_tested(mod, corpus))
    return (covered / len(eligible)) * 100.0


def _build_ghost_findings(active: list[tuple[str, ParsedFunction]]) -> list[Finding]:
    """Flag test functions that execute without assertions."""
    assertionless = [(path, fn) for path, fn in active if fn.assertion_count == 0]
    ghost_sev = Severity.HIGH if (len(assertionless) / max(1, len(active))) > 0.15 else Severity.MEDIUM
    return [
        Finding(
            rule_id="TEST-003", pillar="tests", severity=ghost_sev,
            title="Test fantasma sin aserciones",
            message=f"El test '{fn.qualname}' no contiene aserciones verificables (`assert`/`expect`).",
            file_path=path, line_start=fn.line_start, line_end=fn.line_end,
            measured_value=0, threshold=1,
            recommendation="Añade aserciones explícitas que verifiquen salidas o excepciones esperadas.",
        )
        for path, fn in assertionless
    ]


class TestCoverageEvaluator(BaseEvaluator):
    """Evaluates real or static test coverage (`TEST-001`/`TEST-002`) and test smells (`TEST-003`)."""

    pillar = "tests"

    def __init__(self, coverage_file: Path | None = None, run_tests: bool = False, strict_tools: bool = False) -> None:
        self.coverage_file = coverage_file
        self.run_tests = run_tests
        self.strict_tools = strict_tools

    def evaluate(self, context: ProjectContext) -> PillarRawResult:
        """Evaluate coverage reports or structural test heuristics plus test assertion quality."""
        if not context.source_modules and not context.test_modules:
            return PillarRawResult(pillar=self.pillar, metrics=[], findings=[], metric_scores=[])

        findings: list[Finding] = []
        if self.run_tests:
            err_finding = self._try_run_tests(context.root_path, context.config.test_run)
            if err_finding is not None:
                findings.append(err_finding)

        cov_data = load_coverage_report(context.root_path, self.coverage_file, context.config.tests.coverage_paths)
        if cov_data is not None:
            trust_problem = coverage_trust_problem(cov_data, context)
            if trust_problem is not None:
                findings.append(trust_problem)
                cov_data = None
        if cov_data is not None:
            coverage_mode = "execution_report"
            metrics, metric_scores, cov_findings = self._score_execution_coverage(cov_data, context)
            findings.extend(_evaluate_hotspot_coverage(cov_data, context))
        else:
            coverage_mode = "static_heuristic"
            metrics, metric_scores, cov_findings = self._score_static_coverage(context)
        findings.extend(cov_findings)

        smell_findings, assertion_density = self._evaluate_test_smells(context)
        findings.extend(smell_findings)
        findings.extend(evaluate_mocked_subjects(context.test_modules))
        metrics.append(MetricValue("TEST-003", "Avg Assertions per Test", round(assertion_density, 2), "asserts", "PASS" if assertion_density >= 1.0 or not context.test_modules else "WARN"))
        pyramid_metrics, pyramid_findings = evaluate_test_pyramid(context)
        metrics.extend(pyramid_metrics)
        findings.extend(pyramid_findings)

        return PillarRawResult(
            pillar=self.pillar,
            metrics=metrics,
            findings=self.filter_findings(findings, context),
            metric_scores=metric_scores,
            coverage_mode=coverage_mode,
        )

    def _try_run_tests(self, root_path: Path, test_run: TestRunConfig) -> Finding | None:
        """Run tests on demand and convert runner failures into INFO findings unless strict."""
        try:
            run_project_tests(root_path, test_run.command, test_run.timeout_seconds)
            return None
        except ToolExecutionError as exc:
            if self.strict_tools:
                raise
            return Finding(
                rule_id="TEST-001", pillar=self.pillar, severity=Severity.INFO,
                title="No se pudo completar ejecución automática de tests", message=str(exc),
                file_path=".", line_start=1, line_end=1,
                recommendation="Genera `coverage.xml` o `lcov.info` manualmente y vuelve a escanear.",
            )

    def _score_execution_coverage(self, cov_data: CoverageReportData, context: ProjectContext) -> tuple[list[MetricValue], list[float], list[Finding]]:
        """Build metrics, scores, and `TEST-001` findings from an execution coverage report."""
        thresholds = context.config.tests
        line_cov = cov_data.line_coverage
        metrics = [MetricValue("TEST-001", "Line Coverage", line_cov, "%", "PASS" if line_cov >= thresholds.min_line_coverage else "FAIL")]
        if cov_data.branch_coverage is not None:
            metrics.append(MetricValue("TEST-001-BRANCH", "Branch Coverage", cov_data.branch_coverage, "%", "PASS" if cov_data.branch_coverage >= 60.0 else "WARN"))
        scores = [clamp_metric_score(line_cov, optimal=max(thresholds.min_line_coverage, 85.0), critical=20.0)]
        findings: list[Finding] = []
        if line_cov < thresholds.min_line_coverage:
            findings.append(
                Finding(
                    rule_id="TEST-001", pillar=self.pillar,
                    severity=Severity.HIGH if line_cov < thresholds.low_line_coverage else Severity.MEDIUM,
                    title="Cobertura de líneas por debajo del umbral",
                    message=f"La cobertura medida en '{cov_data.source_file}' es {line_cov:.1f}% (objetivo: >= {thresholds.min_line_coverage:.0f}%).",
                    file_path=cov_data.source_file, line_start=1, line_end=1,
                    measured_value=line_cov, threshold=thresholds.min_line_coverage,
                    recommendation="Añade tests para cubrir los módulos y ramas sin cobertura.",
                )
            )
        return metrics, scores, findings

    def _score_static_coverage(self, context: ProjectContext) -> tuple[list[MetricValue], list[float], list[Finding]]:
        """Build `TEST-002` metrics, scores, and heuristic warnings when no coverage report exists."""
        thresholds = context.config.tests
        source_sloc = sum(m.sloc for m in context.source_modules)
        test_ratio = sum(m.sloc for m in context.test_modules) / max(1, source_sloc)
        mapped_pct = _compute_module_test_mapping(context.source_modules, context.test_modules)

        metrics = [
            MetricValue("TEST-002", "Test-to-Code Ratio", round(test_ratio, 2), "ratio", "PASS" if test_ratio >= thresholds.min_test_to_code_ratio else "WARN"),
            MetricValue("TEST-002-MAP", "Module Test Mapping", round(mapped_pct, 1), "%", "PASS" if mapped_pct >= 60.0 else "WARN"),
        ]
        scores = [
            clamp_metric_score(test_ratio, optimal=max(0.6, thresholds.min_test_to_code_ratio), critical=0.0),
            clamp_metric_score(mapped_pct, optimal=80.0, critical=0.0),
        ]
        findings = [
            Finding(
                rule_id="TEST-002", pillar=self.pillar, severity=Severity.INFO,
                title="Evaluación en modo heurístico estático (sin reporte de cobertura)",
                message="No se encontró `coverage.xml`, `lcov.info` ni `coverage.json`; puntuación del pilar acotada a 75.0/100.",
                file_path=".", line_start=1, line_end=1,
                recommendation="Genera un reporte de cobertura o ejecuta `qeval scan --run-tests`.",
            )
        ]
        if not context.test_modules:
            findings.append(
                Finding(
                    rule_id="TEST-002", pillar=self.pillar, severity=Severity.HIGH,
                    title="No se detectaron archivos de test en el proyecto",
                    message="El repositorio carece de suite de tests automatizados.",
                    file_path=".", line_start=1, line_end=1, measured_value=0, threshold=1,
                    recommendation="Crea una suite de tests unitarios bajo `tests/` o junto a los módulos.",
                )
            )
        elif test_ratio < thresholds.min_test_to_code_ratio:
            findings.append(
                Finding(
                    rule_id="TEST-002", pillar=self.pillar, severity=Severity.MEDIUM,
                    title="Ratio Test-to-Code por debajo del objetivo",
                    message=f"El ratio SLOC test/source es {test_ratio:.2f} (objetivo: >= {thresholds.min_test_to_code_ratio:.2f}).",
                    file_path=context.test_modules[0].rel_path, line_start=1, line_end=1,
                    measured_value=round(test_ratio, 2), threshold=thresholds.min_test_to_code_ratio,
                    recommendation="Amplía la cobertura de casos de prueba sobre la lógica principal.",
                )
            )
        return metrics, scores, findings

    def _evaluate_test_smells(self, context: ProjectContext) -> tuple[list[Finding], float]:
        """Evaluate `TEST-003`: ghost tests, tautologies, sleep calls, skipped tests, and mocks."""
        thresholds = context.config.tests
        test_funcs = [(m.rel_path, fn) for m in context.test_modules for fn in m.functions if fn.is_test]
        if not test_funcs:
            return [], 0.0

        skipped = [item for item in test_funcs if item[1].is_skipped]
        active = [item for item in test_funcs if not item[1].is_skipped]
        avg_assertions = sum(fn.assertion_count for _, fn in active) / max(1, len(active))
        findings = _build_ghost_findings(active)
        findings.extend(_build_tautology_and_sleep_findings(active))
        findings.extend(_build_skipped_and_mock_findings(test_funcs, active, skipped, thresholds))
        return findings, avg_assertions


__all__ = ["TestCoverageEvaluator", "ToolExecutionError", "coverage_trust_problem", "load_coverage_report"]

STALE_TOLERANCE_SECONDS = 2.0


def _newest_code_mtime(context: ProjectContext) -> float:
    """Return the latest modification time among scanned source and test files."""
    newest = 0.0
    for scanned in context.scan_result.source_files + context.scan_result.test_files:
        try:
            newest = max(newest, scanned.path.stat().st_mtime)
        except OSError:
            continue
    return newest


def _coverage_distrust_reason(cov_data: CoverageReportData, context: ProjectContext) -> str | None:
    """Explain why a coverage report cannot be trusted for the current code, if it cannot."""
    if not cov_data.file_coverage:
        return "no contiene detalle por archivo, así que no se puede verificar que corresponda a este código"
    if context.source_modules and not any(
        _match_file_coverage(mod.rel_path, cov_data.file_coverage) is not None for mod in context.source_modules
    ):
        return "no menciona ningún archivo fuente del proyecto"
    if cov_data.path is not None:
        try:
            report_mtime = cov_data.path.stat().st_mtime
        except OSError:
            return None
        if _newest_code_mtime(context) > report_mtime + STALE_TOLERANCE_SECONDS:
            return "es anterior a la última modificación del código (obsoleto)"
    return None


def coverage_trust_problem(cov_data: CoverageReportData, context: ProjectContext) -> Finding | None:
    """Return a `TEST-006` finding when a coverage report is stale, empty, or for other code."""
    reason = _coverage_distrust_reason(cov_data, context)
    if reason is None:
        return None
    return Finding(
        rule_id="TEST-006", pillar="tests", severity=Severity.MEDIUM,
        title="Reporte de cobertura descartado (no fiable)",
        message=f"'{cov_data.source_file}' {reason}; el pilar se evalúa en modo heurístico.",
        file_path=cov_data.source_file, line_start=1, line_end=1,
        recommendation="Regenera la cobertura después del último cambio (`pytest --cov --cov-report=xml` o `qeval scan --run-tests`).",
    )


def _match_file_coverage(rel_path: str, file_cov: dict[str, float]) -> float | None:
    """Resolve line coverage percentage for `rel_path` from per-file coverage entries."""
    if rel_path in file_cov:
        return file_cov[rel_path]
    for cov_path, pct in file_cov.items():
        if rel_path.endswith("/" + cov_path) or cov_path.endswith("/" + rel_path):
            return pct
    target_name = Path(rel_path).name
    matches = [pct for cov_path, pct in file_cov.items() if Path(cov_path).name == target_name]
    return matches[0] if len(matches) == 1 else None


def _evaluate_hotspot_coverage(cov_data: CoverageReportData, context: ProjectContext) -> list[Finding]:
    """Cross-reference complex functions (`CC > max_cyclomatic`) with low per-file coverage (`TEST-004`)."""
    if not cov_data.file_coverage:
        return []
    max_cc = context.config.complexity.max_cyclomatic
    findings: list[Finding] = []
    for mod in context.source_modules:
        pct = _match_file_coverage(mod.rel_path, cov_data.file_coverage)
        if pct is None or pct >= 60.0:
            continue
        complex_fns = [fn for fn in mod.functions if fn.cyclomatic > max_cc]
        if not complex_fns:
            continue
        hottest = max(complex_fns, key=lambda fn: fn.cyclomatic)
        findings.append(
            Finding(
                rule_id="TEST-004",
                pillar="tests",
                severity=Severity.HIGH if pct < 40.0 else Severity.MEDIUM,
                title="Hotspot Coverage: módulo complejo con baja cobertura",
                message=(
                    f"'{mod.rel_path}' tiene cobertura de {pct:.1f}% (< 60%) y contiene "
                    f"'{hottest.qualname}' con CC={hottest.cyclomatic}."
                ),
                file_path=mod.rel_path,
                line_start=hottest.line_start,
                line_end=hottest.line_end,
                measured_value=pct,
                threshold=60.0,
                recommendation="Prioriza tests unitarios sobre las ramas de este módulo complejo.",
            )
        )
    return findings


def _build_tautology_and_sleep_findings(active: list[tuple[str, ParsedFunction]]) -> list[Finding]:
    """Detect tautological assertions (`assert True`) and `time.sleep()` calls in tests (`TEST-003`)."""
    findings: list[Finding] = []
    for path, fn in active:
        if fn.tautological_assertions > 0:
            findings.append(
                Finding(
                    rule_id="TEST-003", pillar="tests", severity=Severity.LOW,
                    title="Aserción tautológica en test",
                    message=f"El test '{fn.qualname}' contiene {fn.tautological_assertions} aserción(es) trivial(es) (`assert True`).",
                    file_path=path, line_start=fn.line_start, line_end=fn.line_end,
                    recommendation="Reemplaza aserciones triviales por verificaciones reales del comportamiento.",
                )
            )
        if fn.has_sleep_call:
            findings.append(
                Finding(
                    rule_id="TEST-003", pillar="tests", severity=Severity.LOW,
                    title="Espera bloqueante (`time.sleep`) en test",
                    message=f"El test '{fn.qualname}' utiliza `time.sleep()`, lo que ralentiza y vuelve frágil la suite.",
                    file_path=path, line_start=fn.line_start, line_end=fn.line_end,
                    recommendation="Mockea el reloj o usa eventos/condiciones asíncronas deterministas.",
                )
            )
    return findings


def _build_skipped_and_mock_findings(
    test_funcs: list[tuple[str, ParsedFunction]],
    active: list[tuple[str, ParsedFunction]],
    skipped: list[tuple[str, ParsedFunction]],
    thresholds: object,
) -> list[Finding]:
    """Detect excessive skipped tests and over-mocked tests (`TEST-003`)."""
    findings: list[Finding] = []
    max_skip = getattr(thresholds, "max_skipped_ratio", 0.10)
    skipped_ratio = len(skipped) / len(test_funcs)
    if skipped_ratio > max_skip:
        findings.append(
            Finding(
                rule_id="TEST-003", pillar="tests", severity=Severity.LOW,
                title="Porcentaje elevado de tests deshabilitados (skipped)",
                message=f"{len(skipped)} de {len(test_funcs)} tests ({skipped_ratio:.0%}) están omitidos.",
                file_path=skipped[0][0], line_start=skipped[0][1].line_start, line_end=skipped[0][1].line_end,
                measured_value=round(skipped_ratio * 100.0, 1), threshold=round(max_skip * 100.0, 1),
                recommendation="Corrige o elimina los tests permanentemente deshabilitados.",
            )
        )
    max_mocks = getattr(thresholds, "max_mocks_per_test", 5)
    for path, fn in active:
        if fn.mock_count > max_mocks:
            findings.append(
                Finding(
                    rule_id="TEST-003", pillar="tests", severity=Severity.LOW,
                    title="Sobre-abuso de mocks en test",
                    message=f"El test '{fn.qualname}' utiliza {fn.mock_count} mocks (límite: {max_mocks}).",
                    file_path=path, line_start=fn.line_start, line_end=fn.line_end,
                    measured_value=fn.mock_count, threshold=max_mocks,
                    recommendation="Reduce el acoplamiento de la unidad bajo prueba o usa stubs ligeros en memoria.",
                )
            )
    return findings
