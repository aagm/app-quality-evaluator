"""Diff coverage for `qeval check`: did the tests execute the lines that changed? (TEST-007, TEST-008)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from qeval.config import QEvalConfig
from qeval.delta import run_git
from qeval.evaluators.coverage_parsers import (
    CoverageReportData,
    TestRunnerTimeoutError,
    TestRunnerUnavailableError,
    ToolExecutionError,
    load_coverage_report,
    run_project_tests,
)
from qeval.models import Finding, Severity
from qeval.parsers.base import ProjectContext

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
LINE_REPORT_CANDIDATES: tuple[str, ...] = (
    "coverage.xml",
    "coverage/cobertura-coverage.xml",
    "lcov.info",
    "coverage/lcov.info",
    "coverage.json",
    "coverage/coverage-final.json",
)
MTIME_TOLERANCE_S = 2.0
MAX_FILES_IN_MESSAGE = 5


# --- Changed lines ---------------------------------------------------------------------------


def parse_unified_diff(diff: str) -> dict[str, set[int]]:
    """Map each file of a `git diff -U0` to the line numbers it adds or modifies (new side)."""
    changed: dict[str, set[int]] = {}
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            current = target[2:] if target.startswith("b/") else None
            continue
        match = HUNK_RE.match(line) if current else None
        count = int(match.group(2) or "1") if match else 0
        if count:  # `+N,0` hunks only delete lines
            start = int(match.group(1))
            changed.setdefault(current, set()).update(range(start, start + count))
    return changed


def changed_lines(target: Path, commit: str) -> dict[str, set[int]]:
    """Lines added or modified in the working tree under `target` since `commit` (untracked files count whole)."""
    raw = run_git(target, "-c", "core.quotePath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--relative", "-M", commit)
    changed = parse_unified_diff(raw.decode("utf-8", errors="ignore"))
    untracked = run_git(target, "-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard")
    for rel in untracked.decode("utf-8", errors="ignore").splitlines():
        path = target / rel
        try:
            count = len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
        except OSError:
            continue
        changed[rel] = set(range(1, count + 1))
    return changed


# --- Result model ----------------------------------------------------------------------------


@dataclass
class FileDiffCoverage:
    """Changed executable lines of one file, split into covered and uncovered."""

    path: str
    covered: list[int]
    uncovered: list[int]
    in_report: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize per-file diff coverage."""
        return {"path": self.path, "covered": len(self.covered), "uncovered_lines": self.uncovered, "in_report": self.in_report}


@dataclass
class DiffCoverage:
    """Diff coverage outcome: `status` is ok, no-lines, no-report, stale or tests-failed."""

    status: str
    threshold: float
    report: str | None = None
    files: list[FileDiffCoverage] = field(default_factory=list)
    note: str = ""

    @property
    def total(self) -> int:
        """Changed executable lines measured."""
        return sum(len(f.covered) + len(f.uncovered) for f in self.files)

    @property
    def covered(self) -> int:
        """Changed executable lines the tests executed."""
        return sum(len(f.covered) for f in self.files)

    @property
    def percent(self) -> float | None:
        """Covered share of changed executable lines, or None when nothing was measured."""
        return round(100.0 * self.covered / self.total, 1) if self.total else None

    def summary(self) -> str:
        """One-line human summary for the text report."""
        if self.status == "ok" and self.percent is not None:
            return f"Cobertura de líneas cambiadas: {self.percent:.1f}% ({self.covered}/{self.total}, mínimo {self.threshold:.0f}%) · {self.report}"
        return f"Cobertura de líneas cambiadas: {self.note}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize the diff coverage result."""
        return {
            "status": self.status, "percent": self.percent, "covered": self.covered, "total": self.total,
            "threshold": self.threshold, "report": self.report, "note": self.note,
            "files": [f.to_dict() for f in self.files],
        }


# --- Matching report paths to project paths ---------------------------------------------------


def _relative_to(path: str, root: Path) -> str | None:
    """Return `path` relative to `root` when it is absolute and inside it."""
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return None


def _report_index(data: CoverageReportData, root: Path) -> dict[str, dict[int, bool]]:
    """Re-key report line hits by project-relative path (absolute paths and Cobertura sources)."""
    prefixes = [rel for src in data.source_dirs if Path(src).is_absolute() and (rel := _relative_to(src, root)) is not None]
    index: dict[str, dict[int, bool]] = {}
    for key, hits in data.line_hits.items():
        if Path(key).is_absolute():
            rel = _relative_to(key, root)
            if rel is not None:
                index[rel] = hits
            continue
        index[key] = hits
        for prefix in prefixes:
            if prefix not in ("", "."):
                index[f"{prefix}/{key}"] = hits
    return index


def _lookup(rel: str, index: dict[str, dict[int, bool]]) -> dict[int, bool] | None:
    """Find the hits for `rel` exactly, or by an unambiguous path-suffix match."""
    if rel in index:
        return index[rel]
    matches = [hits for key, hits in index.items() if rel.endswith("/" + key) or key.endswith("/" + rel)]
    return matches[0] if len(matches) == 1 else None


# --- Computation ------------------------------------------------------------------------------


def _code_lines(context: ProjectContext) -> dict[str, set[int]]:
    """Code (non-blank, non-comment) line numbers of every source module, by relative path."""
    return {mod.rel_path: {number for number, _ in mod.normalized_lines} for mod in context.source_modules}


def _find_line_report(root: Path, explicit: Path | None) -> CoverageReportData | None:
    """Load the first coverage report that carries per-line data."""
    candidates = [explicit] if explicit is not None else [Path(rel) for rel in LINE_REPORT_CANDIDATES]
    for candidate in candidates:
        data = load_coverage_report(root, candidate, [])
        if data is not None and data.line_hits:
            return data
    return None


def _file_coverage(rel: str, lines: set[int], index: dict[str, dict[int, bool]]) -> FileDiffCoverage:
    """Split the changed code lines of one file into covered and uncovered."""
    hits = _lookup(rel, index)
    if hits is None:
        return FileDiffCoverage(rel, [], sorted(lines), in_report=False)
    executable = sorted(line for line in lines if line in hits)
    return FileDiffCoverage(rel, [n for n in executable if hits[n]], [n for n in executable if not hits[n]])


def _is_stale(data: CoverageReportData, root: Path, paths: list[str]) -> bool:
    """True when some changed file was modified after the coverage report was written."""
    if data.path is None:
        return True
    report_time = data.path.stat().st_mtime
    newest = max((root / rel).stat().st_mtime for rel in paths if (root / rel).exists())
    return newest > report_time + MTIME_TOLERANCE_S


def _changed_code_lines(target: Path, commit: str, context: ProjectContext) -> dict[str, set[int]]:
    """Changed lines restricted to code lines of source modules (tests, docs and comments excluded)."""
    code = _code_lines(context)
    relevant: dict[str, set[int]] = {}
    for rel, lines in changed_lines(target, commit).items():
        kept = lines & code.get(rel, set())
        if kept:
            relevant[rel] = kept
    return relevant


def _measure_files(data: CoverageReportData, root: Path, relevant: dict[str, set[int]]) -> list[FileDiffCoverage]:
    """Per-file diff coverage for files in a language the report measures."""
    index = _report_index(data, root)
    languages = {Path(key).suffix for key in index}
    files = [_file_coverage(rel, lines, index) for rel, lines in sorted(relevant.items()) if Path(rel).suffix in languages]
    return [f for f in files if f.covered or f.uncovered]


def compute_diff_coverage(
    target: Path,
    commit: str,
    context: ProjectContext,
    threshold: float,
    explicit_report: Path | None = None,
) -> DiffCoverage:
    """Measure which changed source lines the latest coverage report shows as executed."""
    relevant = _changed_code_lines(target, commit, context)
    if not relevant:
        return DiffCoverage("no-lines", threshold, note="no hay líneas de código fuente cambiadas.")
    data = _find_line_report(target, explicit_report)
    if data is None:
        return DiffCoverage("no-report", threshold, note="sin reporte de cobertura por línea (genera coverage.xml/lcov.info o usa --run-tests).")
    if _is_stale(data, target, list(relevant)):
        return DiffCoverage("stale", threshold, report=data.source_file, note=f"'{data.source_file}' es anterior a los cambios; regenera la cobertura.")
    files = _measure_files(data, target, relevant)
    if not files:
        return DiffCoverage("no-lines", threshold, report=data.source_file, note="el reporte no cubre el lenguaje de los archivos cambiados.")
    return DiffCoverage("ok", threshold, report=data.source_file, files=files)


# --- Findings ---------------------------------------------------------------------------------


def _ranges(lines: list[int]) -> str:
    """Compress sorted line numbers into `3-7,10` ranges."""
    parts: list[str] = []
    start = prev = None
    for number in lines:
        if start is None:
            start = prev = number
        elif number == prev + 1:
            prev = number
        else:
            parts.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = number
    if start is not None:
        parts.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(parts)


def _uncovered_detail(result: DiffCoverage) -> str:
    """List the worst files with their uncovered line ranges."""
    worst = sorted((f for f in result.files if f.uncovered), key=lambda f: -len(f.uncovered))
    parts = [
        f"{f.path}:{_ranges(f.uncovered)}" + ("" if f.in_report else " (no aparece en el reporte)")
        for f in worst[:MAX_FILES_IN_MESSAGE]
    ]
    extra = len(worst) - MAX_FILES_IN_MESSAGE
    return "; ".join(parts) + (f"; y {extra} archivo(s) más" if extra > 0 else "")


def _low_coverage_finding(result: DiffCoverage) -> Finding:
    """TEST-007 for changed lines covered below the threshold."""
    worst = max(result.files, key=lambda f: len(f.uncovered))
    return Finding(
        rule_id="TEST-007", pillar="tests", severity=Severity.HIGH,
        title="Líneas cambiadas sin cubrir por los tests",
        message=(
            f"Solo el {result.percent:.1f}% de las {result.total} líneas cambiadas ejecutables se ejecutan en los tests "
            f"(mínimo {result.threshold:.0f}%). Sin cubrir: {_uncovered_detail(result)}."
        ),
        file_path=worst.path, line_start=worst.uncovered[0], line_end=worst.uncovered[-1],
        measured_value=result.percent, threshold=result.threshold,
        recommendation="Añade tests que ejecuten esas líneas (no basta con importarlas) y regenera la cobertura.",
    )


def _missing_coverage_finding(result: DiffCoverage, required: bool) -> Finding:
    """TEST-007 when no trustworthy per-line report exists for the change."""
    return Finding(
        rule_id="TEST-007", pillar="tests", severity=Severity.HIGH if required else Severity.MEDIUM,
        title="Cobertura de las líneas cambiadas no verificable",
        message=f"No se pudo medir la cobertura del cambio: {result.note}",
        file_path=result.report or ".", line_start=1, line_end=1,
        recommendation="Ejecuta los tests con cobertura después del último cambio (`qeval check --run-tests`).",
    )


def diff_coverage_findings(result: DiffCoverage, required: bool) -> list[Finding]:
    """Turn a diff coverage result into check findings."""
    if result.status == "ok" and result.percent is not None and result.percent < result.threshold:
        return [_low_coverage_finding(result)]
    if result.status == "stale" or (result.status == "no-report" and required):
        return [_missing_coverage_finding(result, required)]
    return []


def failing_tests_finding(exc: ToolExecutionError) -> Finding:
    """TEST-008 when `--run-tests` finds a red test suite."""
    return Finding(
        rule_id="TEST-008", pillar="tests", severity=Severity.HIGH,
        title="La suite de tests falla",
        message=str(exc), file_path=".", line_start=1, line_end=1,
        recommendation="Haz que los tests pasen sin borrarlos, saltarlos ni relajar sus aserciones.",
    )


def evaluate_change_coverage(
    target: Path,
    commit: str,
    context: ProjectContext,
    config: QEvalConfig,
    run_tests: bool = False,
    explicit_report: Path | None = None,
) -> tuple[DiffCoverage, list[Finding]]:
    """Optionally run the tests, then measure diff coverage and build its findings."""
    gate = config.quality_gate
    if run_tests:
        try:
            run_project_tests(target, config.test_run.command, config.test_run.timeout_seconds)
        except (TestRunnerUnavailableError, TestRunnerTimeoutError) as exc:
            return DiffCoverage("no-report", gate.min_diff_coverage, note=f"no se pudieron ejecutar los tests: {exc}"), []
        except ToolExecutionError as exc:
            return DiffCoverage("tests-failed", gate.min_diff_coverage, note="la suite de tests falla."), [failing_tests_finding(exc)]
    result = compute_diff_coverage(target, commit, context, gate.min_diff_coverage, explicit_report)
    return result, diff_coverage_findings(result, gate.require_diff_coverage)
