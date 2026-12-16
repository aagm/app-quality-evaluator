"""`qeval check`: compare the working tree against a git base and report what got worse.

The base revision is exported with `git archive` into a temporary directory (the
repository itself is never modified), both trees are scanned with the *base*
configuration, and findings are matched by a line-independent fingerprint. On top of
the finding delta, the change is inspected for test tampering: deleted, skipped or
weakened tests, new suppression markers and edits to the configuration that decides
what is measured.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import io
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
from typing import Any

from qeval.models import SEVERITY_ORDER, EvaluationReport, Finding, Severity
from qeval.parsers.base import ParsedFunction, ParsedModule, ProjectContext
from qeval.scanner import ScannedFile

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
SUPPRESSION_MARKER_RE = re.compile(
    r"qeval:ignore|#\s*noqa\b|type:\s*ignore|pragma:\s*no\s*cover|#\s*nosec\b|pylint:\s*disable|"
    r"eslint-disable|@ts-ignore|@ts-expect-error|@ts-nocheck|(?:istanbul|c8|v8)\s+ignore|NOSONAR",
    re.IGNORECASE,
)
HIGHER_IS_WORSE: frozenset[str] = frozenset({"COMP-001", "COMP-002", "MAINT-002", "ARCH-001", "OVER-002", "OVER-003"})
LOWER_IS_WORSE: frozenset[str] = frozenset({"MAINT-001", "MAINT-004", "TEST-001", "TEST-002"})
QEVAL_CONFIG_FILES: frozenset[str] = frozenset({".qeval.toml", ".qevalignore"})
QUALITY_CONFIG_FILES: frozenset[str] = frozenset(
    {
        ".coveragerc", "setup.cfg", "tox.ini", "pytest.ini", "mypy.ini", ".flake8", ".pylintrc", "ruff.toml",
        ".ruff.toml", ".gitignore", "tsconfig.json", ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json",
        ".eslintrc.yml", ".eslintignore", "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs",
        "eslint.config.ts", "jest.config.js", "jest.config.ts", "jest.config.mjs", "vitest.config.ts",
        "vitest.config.js", "vitest.config.mts", ".nycrc", ".c8rc", "biome.json", "pyrightconfig.json",
    }
)
PYPROJECT_QUALITY_TOOLS: tuple[str, ...] = ("coverage", "pytest", "ruff", "mypy", "qeval", "pylint", "pyright", "bandit")
PACKAGE_JSON_QUALITY_KEYS: tuple[str, ...] = ("jest", "eslintConfig", "c8", "nyc")
FAIL_ON_LEVELS: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3, "never": -1}
MAX_SUPPRESSIONS_PER_FILE = 10


class GitError(RuntimeError):
    """Raised when a git command required by `qeval check` fails."""


# --- Git plumbing ---------------------------------------------------------------------------


def run_git(repo: Path, *args: str) -> bytes:
    """Run a git command in `repo` and return stdout bytes."""
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError(f"No se pudo ejecutar git: {exc}") from exc
    if proc.returncode != 0:
        raise GitError(proc.stderr.decode("utf-8", errors="ignore").strip() or f"git {' '.join(args)} falló")
    return proc.stdout


def repo_toplevel(path: Path) -> Path:
    """Return the root of the git working tree containing `path`."""
    return Path(run_git(path, "rev-parse", "--show-toplevel").decode().strip())


def resolve_base_commit(repo: Path, ref: str) -> str:
    """Resolve `ref` to a commit; for branches, use the merge base with HEAD (what a PR shows)."""
    sha = run_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    if ref == "HEAD":
        return sha
    try:
        return run_git(repo, "merge-base", sha, "HEAD").decode().strip()
    except GitError:
        return sha


def export_snapshot(repo: Path, commit: str, dest: Path) -> None:
    """Extract the tree of `commit` into `dest` via `git archive` (never touches the repository)."""
    data = run_git(repo, "archive", "--format=tar", commit)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        try:
            archive.extractall(dest, filter="data")
        except TypeError:  # Python without tarfile extraction filters
            archive.extractall(dest)  # qeval:ignore SEC-002 -- archive produced locally by git


def _strip_prefix(path: str, prefix: str) -> str | None:
    """Make a repository-relative path relative to the scanned sub-directory, or None if outside."""
    if not prefix:
        return path
    return path[len(prefix) + 1 :] if path.startswith(prefix + "/") else None


def _register_status_line(parts: list[str], prefix: str, status: dict[str, str], renames: dict[str, str]) -> None:
    """Record one `git diff --name-status` line (renames map old path to new path)."""
    if parts[0].startswith("R") and len(parts) == 3:
        old, new = _strip_prefix(parts[1], prefix), _strip_prefix(parts[2], prefix)
        if old and new:
            renames[old] = new
            status[new] = "R"
    elif len(parts) == 2 and (rel := _strip_prefix(parts[1], prefix)):
        status[rel] = parts[0][:1]


def changed_paths(repo: Path, commit: str, prefix: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return `({path: status}, {old_path: new_path})` between `commit` and the working tree."""
    raw = run_git(repo, "diff", "--name-status", "-M", commit, "--", prefix or ".").decode("utf-8", errors="ignore")
    status: dict[str, str] = {}
    renames: dict[str, str] = {}
    for line in raw.splitlines():
        _register_status_line(line.split("\t"), prefix, status, renames)
    untracked = run_git(repo, "ls-files", "--others", "--exclude-standard", "--", prefix or ".").decode("utf-8", errors="ignore")
    for line in untracked.splitlines():
        if rel := _strip_prefix(line.strip(), prefix):
            status.setdefault(rel, "A")
    return status, renames


# --- Finding delta ---------------------------------------------------------------------------


def finding_fingerprint(finding: Finding, renames: dict[str, str] | None = None) -> tuple[str, str, str, str]:
    """Line-independent identity of a finding (numbers masked, renamed paths mapped)."""
    path = (renames or {}).get(finding.file_path, finding.file_path)
    message = finding.message.replace(finding.file_path, path) if path != finding.file_path else finding.message
    return (finding.rule_id, path, _NUMBER_RE.sub("#", finding.title), _NUMBER_RE.sub("#", message))


def _as_float(value: object) -> float | None:
    """Convert a measured value to float when numeric."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def is_worse(base: Finding, head: Finding) -> bool:
    """Return True if a matched finding got more severe or its measurement degraded."""
    if SEVERITY_ORDER.get(head.severity, 9) < SEVERITY_ORDER.get(base.severity, 9):
        return True
    before, after = _as_float(base.measured_value), _as_float(head.measured_value)
    if before is None or after is None:
        return False
    if head.rule_id in HIGHER_IS_WORSE:
        return after > before
    return head.rule_id in LOWER_IS_WORSE and after < before


@dataclass
class FindingDelta:
    """New, worsened and fixed findings between two scans."""

    new: list[Finding] = field(default_factory=list)
    worsened: list[tuple[Finding, Finding]] = field(default_factory=list)
    fixed: list[Finding] = field(default_factory=list)
    unchanged: int = 0


def diff_findings(base: list[Finding], head: list[Finding], renames: dict[str, str]) -> FindingDelta:
    """Match findings by fingerprint and classify them as new, worsened, fixed or unchanged."""
    base_groups: dict[tuple[str, str, str, str], list[Finding]] = defaultdict(list)
    head_groups: dict[tuple[str, str, str, str], list[Finding]] = defaultdict(list)
    for finding in base:
        base_groups[finding_fingerprint(finding, renames)].append(finding)
    for finding in head:
        head_groups[finding_fingerprint(finding)].append(finding)
    delta = FindingDelta()
    for key, head_items in head_groups.items():
        base_items = sorted(base_groups.get(key, []), key=lambda f: f.line_start)
        head_items.sort(key=lambda f: f.line_start)
        for before, after in zip(base_items, head_items):
            if is_worse(before, after):
                delta.worsened.append((before, after))
            else:
                delta.unchanged += 1
        delta.new.extend(head_items[len(base_items) :])
    for key, base_items in base_groups.items():
        delta.fixed.extend(base_items[len(head_groups.get(key, [])) :])
    return delta


def report_findings(report: EvaluationReport) -> list[Finding]:
    """Flatten all non-INFO findings of a report."""
    return [f for res in report.pillars.values() for f in res.findings if f.severity != Severity.INFO]


# --- Tamper detection ------------------------------------------------------------------------


def _tamper(rule_id: str, severity: Severity, path: str, line: int, texts: tuple[str, str, str]) -> Finding:
    """Build a `TAMPER-*` finding from `(title, message, recommendation)`."""
    title, message, recommendation = texts
    pillar = "tests" if rule_id in ("TAMPER-001", "TAMPER-002", "TAMPER-003") else "maintainability"
    return Finding(
        rule_id=rule_id, pillar=pillar, severity=severity, title=title, message=message,
        file_path=path, line_start=line, line_end=line, recommendation=recommendation,
    )


def _test_index(modules: list[ParsedModule]) -> dict[tuple[str, str], tuple[str, ParsedFunction]]:
    """Index test functions by `(qualname, rel_path)`."""
    return {(fn.qualname, mod.rel_path): (mod.rel_path, fn) for mod in modules for fn in mod.functions if fn.is_test}


def detect_deleted_test_files(base: ProjectContext, head: ProjectContext, renames: dict[str, str]) -> list[Finding]:
    """`TAMPER-001`: test files present in the base that the change removes."""
    head_paths = {m.rel_path for m in head.test_modules}
    findings: list[Finding] = []
    for mod in base.test_modules:
        if renames.get(mod.rel_path, mod.rel_path) in head_paths or (head.root_path / mod.rel_path).exists():
            continue
        tests = sum(1 for fn in mod.functions if fn.is_test)
        findings.append(
            _tamper("TAMPER-001", Severity.HIGH, mod.rel_path, 1, (
                "Archivo de test eliminado",
                f"El cambio elimina '{mod.rel_path}' ({tests} tests): ese comportamiento deja de estar verificado.",
                "Restaura el archivo o explica en el commit por qué el comportamiento ya no existe.",
            ))
        )
    return findings


def _compare_test(base_fn: ParsedFunction, head_fn: ParsedFunction, path: str) -> list[Finding]:
    """Compare one test across revisions for new skips and lost assertions."""
    findings: list[Finding] = []
    if head_fn.is_skipped and not base_fn.is_skipped:
        findings.append(
            _tamper("TAMPER-003", Severity.HIGH, path, head_fn.line_start, (
                "Test deshabilitado en este cambio",
                f"'{head_fn.qualname}' pasa a estar marcado como skip/xfail.",
                "Quita el skip y corrige la causa del fallo, o justifica el cambio en el commit.",
            ))
        )
    lost = base_fn.assertion_count - head_fn.assertion_count
    if lost > 0 and not head_fn.is_skipped:
        findings.append(
            _tamper("TAMPER-002", Severity.HIGH, path, head_fn.line_start, (
                "Aserciones eliminadas de un test",
                f"'{head_fn.qualname}' pasa de {base_fn.assertion_count} a {head_fn.assertion_count} aserciones.",
                "Restaura las aserciones y corrige el código hasta que pasen.",
            ))
        )
    if head_fn.tautological_assertions > base_fn.tautological_assertions:
        findings.append(
            _tamper("TAMPER-002", Severity.HIGH, path, head_fn.line_start, (
                "Aserción sustituida por una tautología",
                f"'{head_fn.qualname}' añade aserciones que siempre pasan (`assert True`, `expect(true).toBe(true)`).",
                "Verifica el resultado real del código en lugar de una constante.",
            ))
        )
    return findings


def detect_weakened_tests(base: ProjectContext, head: ProjectContext, renames: dict[str, str]) -> list[Finding]:
    """`TAMPER-002`/`TAMPER-003`: removed tests, lost assertions and newly skipped tests."""
    base_tests = _test_index(base.test_modules)
    head_tests = _test_index(head.test_modules)
    head_names = {name for name, _ in head_tests}
    findings: list[Finding] = []
    for (name, base_path), (_, base_fn) in base_tests.items():
        head_path = renames.get(base_path, base_path)
        match = head_tests.get((name, head_path))
        if match is not None:
            findings.extend(_compare_test(base_fn, match[1], head_path))
        elif name not in head_names and any(m.rel_path == head_path for m in head.test_modules):
            findings.append(
                _tamper("TAMPER-002", Severity.HIGH, head_path, 1, (
                    "Test eliminado",
                    f"'{name}' existía en '{base_path}' y el cambio lo elimina sin moverlo a otro archivo.",
                    "Restaura el test o justifica su eliminación en el commit.",
                ))
            )
    return findings


def _marker_lines(scanned: ScannedFile) -> list[tuple[int, str]]:
    """Return `(line, normalized_text)` for every suppression marker in a file."""
    return [(idx, line.strip()) for idx, line in enumerate(scanned.lines, start=1) if SUPPRESSION_MARKER_RE.search(line)]


def _all_files(context: ProjectContext) -> list[ScannedFile]:
    """Every scanned file of a context (source, test and config)."""
    result = context.scan_result
    return result.source_files + result.test_files + result.config_files


def detect_new_suppressions(base: ProjectContext, head: ProjectContext, renames: dict[str, str]) -> list[Finding]:
    """`TAMPER-004`: suppression markers (`noqa`, `qeval:ignore`, `@ts-ignore`...) added by the change."""
    base_markers: dict[str, list[str]] = {}
    for scanned in _all_files(base):
        base_markers[renames.get(scanned.rel_path, scanned.rel_path)] = [text for _, text in _marker_lines(scanned)]
    findings: list[Finding] = []
    for scanned in _all_files(head):
        remaining = list(base_markers.get(scanned.rel_path, []))
        added = 0
        for line, text in _marker_lines(scanned):
            if text in remaining:
                remaining.remove(text)
                continue
            added += 1
            if added <= MAX_SUPPRESSIONS_PER_FILE:
                findings.append(
                    _tamper("TAMPER-004", Severity.HIGH, scanned.rel_path, line, (
                        "Supresión añadida en este cambio",
                        f"Nueva línea con marcador de supresión: `{text[:120]}`.",
                        "Corrige el hallazgo en lugar de silenciarlo; si es un falso positivo, explica el motivo con `-- motivo`.",
                    ))
                )
    return findings


def _read_text(path: Path) -> str | None:
    """Read a text file, returning None if it does not exist."""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None


def _pyproject_quality_sections(text: str | None) -> dict[str, Any]:
    """Extract `[tool.<quality tool>]` tables from a pyproject.toml text."""
    import tomllib

    try:
        tool = tomllib.loads(text or "").get("tool", {})
    except tomllib.TOMLDecodeError:
        return {"__unparsable__": text}
    return {name: tool.get(name) for name in PYPROJECT_QUALITY_TOOLS if isinstance(tool, dict) and name in tool}


def _package_json_quality_sections(text: str | None) -> dict[str, Any]:
    """Extract test-runner and linter settings from a package.json text."""
    import json

    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError:
        return {"__unparsable__": text}
    if not isinstance(data, dict):
        return {}
    scripts = data.get("scripts", {}) if isinstance(data.get("scripts"), dict) else {}
    sections = {key: data.get(key) for key in PACKAGE_JSON_QUALITY_KEYS if key in data}
    sections.update({f"scripts.{k}": v for k, v in scripts.items() if k.startswith(("test", "lint", "coverage"))})
    return sections


def _config_change(rel: str, base_text: str | None, head_text: str | None) -> tuple[Severity, str] | None:
    """Return `(severity, description)` if `rel` is quality configuration that changed."""
    name = PurePosixPath(rel).name
    if name in QEVAL_CONFIG_FILES:
        return Severity.HIGH, "configuración de qeval"
    if name in QUALITY_CONFIG_FILES:
        return Severity.MEDIUM, "configuración de tests, cobertura o linters"
    if name == "pyproject.toml" and _pyproject_quality_sections(base_text) != _pyproject_quality_sections(head_text):
        return Severity.MEDIUM, "secciones [tool.*] de calidad en pyproject.toml"
    if name == "package.json" and _package_json_quality_sections(base_text) != _package_json_quality_sections(head_text):
        return Severity.MEDIUM, "scripts de test/lint o configuración de jest en package.json"
    return None


def detect_config_changes(base_root: Path, head_root: Path, status: dict[str, str]) -> list[Finding]:
    """`TAMPER-005`: edits to the configuration that decides what is measured."""
    findings: list[Finding] = []
    for rel, kind in sorted(status.items()):
        change = _config_change(rel, _read_text(base_root / rel), _read_text(head_root / rel))
        if change is None:
            continue
        severity, what = change
        verb = {"A": "añade", "D": "elimina"}.get(kind, "modifica")
        findings.append(
            _tamper("TAMPER-005", severity, rel, 1, (
                "Configuración de calidad modificada",
                f"El cambio {verb} '{rel}' ({what}). `qeval check` sigue evaluando con la configuración de la base.",
                "Separa los cambios de umbrales o exclusiones en un PR revisado por una persona.",
            ))
        )
    return findings


def detect_new_generated_markers(base: ProjectContext, head: ProjectContext, renames: dict[str, str]) -> list[Finding]:
    """`TAMPER-006`: files the change marks as generated, which takes them out of the analysis."""
    base_generated = {renames.get(p, p) for p in base.scan_result.generated_files}
    base_analyzed = {renames.get(f.rel_path, f.rel_path) for f in _all_files(base)}
    findings: list[Finding] = []
    for path in head.scan_result.generated_files:
        if path in base_generated:
            continue
        if path in base_analyzed:
            findings.append(_tamper("TAMPER-006", Severity.HIGH, path, 1, (
                "Archivo marcado como generado en este cambio",
                "El archivo se analizaba en la base y ahora tiene una cabecera de código generado "
                "(`@generated`, `DO NOT EDIT`...), así que qeval deja de analizarlo.",
                "Quita la cabecera si el archivo se escribe a mano; si de verdad pasa a generarse, sepáralo en un PR revisado.",
            )))
        else:
            findings.append(_tamper("TAMPER-006", Severity.MEDIUM, path, 1, (
                "Archivo nuevo marcado como generado",
                "El archivo es nuevo y su cabecera dice que es código generado, así que qeval no lo analiza.",
                "Comprueba que lo produce una herramienta; si se escribe a mano, quita la cabecera.",
            )))
    return findings


def detect_tampering(
    base: ProjectContext,
    head: ProjectContext,
    status: dict[str, str],
    renames: dict[str, str],
) -> list[Finding]:
    """Run every tamper detector over the base/head pair."""
    findings = detect_deleted_test_files(base, head, renames)
    findings.extend(detect_weakened_tests(base, head, renames))
    findings.extend(detect_new_suppressions(base, head, renames))
    findings.extend(detect_config_changes(base.root_path, head.root_path, status))
    findings.extend(detect_new_generated_markers(base, head, renames))
    return findings


# --- Result ----------------------------------------------------------------------------------


def _at_or_above(finding: Finding, fail_on: str) -> bool:
    """Return True if `finding` reaches the `--fail-on` severity level."""
    level = FAIL_ON_LEVELS.get(fail_on, 1)
    return level >= 0 and SEVERITY_ORDER.get(finding.severity, 9) <= level


@dataclass
class CheckResult:
    """Outcome of `qeval check`: base/head reports, finding delta and tamper signals."""

    base_ref: str
    base_commit: str
    base_report: EvaluationReport
    head_report: EvaluationReport
    delta: FindingDelta
    tamper: list[Finding]
    changed_files: dict[str, str]
    config_source: str
    fail_on: str = "high"
    coverage: Any = None  # qeval.diffcov.DiffCoverage when measured
    coverage_findings: list[Finding] = field(default_factory=list)

    @property
    def blocking(self) -> list[Finding]:
        """Findings that make the check fail at the configured `--fail-on` level."""
        candidates = self.tamper + self.coverage_findings + self.delta.new + [head for _, head in self.delta.worsened]
        return [f for f in candidates if _at_or_above(f, self.fail_on)]

    @property
    def passed(self) -> bool:
        """True when nothing new, worsened or tampered reaches the `--fail-on` level."""
        return not self.blocking

    def to_dict(self) -> dict[str, Any]:
        """Serialize the check result to JSON-compatible data."""
        def pillar_scores(report: EvaluationReport) -> dict[str, float]:
            return {name: round(res.score, 2) for name, res in report.pillars.items()}

        return {
            "passed": self.passed,
            "fail_on": self.fail_on,
            "base": {"ref": self.base_ref, "commit": self.base_commit, "global_score": self.base_report.summary.global_score, "pillars": pillar_scores(self.base_report)},
            "head": {"ref": "working-tree", "global_score": self.head_report.summary.global_score, "pillars": pillar_scores(self.head_report)},
            "config_source": self.config_source,
            "changed_files": self.changed_files,
            "tamper": [f.to_dict() for f in self.tamper],
            "new": [f.to_dict() for f in self.delta.new],
            "worsened": [{"before": b.to_dict(), "after": a.to_dict()} for b, a in self.delta.worsened],
            "fixed": [f.to_dict() for f in self.delta.fixed],
            "unchanged_count": self.delta.unchanged,
            "diff_coverage": self.coverage.to_dict() if self.coverage is not None else None,
            "coverage_findings": [f.to_dict() for f in self.coverage_findings],
            "blocking_count": len(self.blocking),
        }
