"""Orchestration, rendering and Claude Code hook mode for `qeval check`."""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

from qeval.config import ConfigError, QEvalConfig, load_config
from qeval.delta import (
    CheckResult,
    GitError,
    changed_paths,
    detect_tampering,
    diff_findings,
    export_snapshot,
    repo_toplevel,
    report_findings,
    resolve_base_commit,
)
from qeval.diffcov import evaluate_change_coverage
from qeval.models import SEVERITY_ORDER, EvaluationReport, Finding, Severity
from qeval.pipeline import ScanOptions, run_scan_with_context
from qeval.progress import report as report_progress
from qeval.scanner import read_ignore_file

SHORT_SEVERITY: dict[Severity, str] = {
    Severity.CRITICAL: "CRIT", Severity.HIGH: "HIGH", Severity.MEDIUM: "MED ", Severity.LOW: "LOW ", Severity.INFO: "INFO",
}
HOOK_INSTRUCTION = (
    "qeval check ha bloqueado el final del turno. Corrige los hallazgos bloqueantes; si alguno es intencionado "
    "(por ejemplo, un test eliminado a propósito), explícaselo al usuario en lugar de ocultarlo."
)


def _check_config(head_root: Path, base_root: Path, trust_head: bool) -> tuple[QEvalConfig, str]:
    """Load the configuration both scans share: the base's, unless `--trust-head-config`."""
    source_root = head_root if trust_head else base_root
    config_file = source_root / ".qeval.toml"
    if config_file.is_file():
        config, source = load_config(head_root, config_path=config_file), ("head" if trust_head else "base")
    else:
        config, source = QEvalConfig(project_name=head_root.name), "default"
    config.tests.coverage_paths = []  # coverage artifacts are not versioned: compare both trees statically
    config.ai.enabled = False
    return config, source


@dataclass
class CoverageOptions:
    """How `qeval check` measures the coverage of changed lines."""

    run_tests: bool = False
    report: Path | None = None
    enabled: bool = True


def run_check(
    target: Path,
    base_ref: str = "HEAD",
    fail_on: str = "high",
    trust_head_config: bool = False,
    selected_pillars: list[str] | None = None,
    coverage: CoverageOptions | None = None,
) -> CheckResult:
    """Scan base and working tree with the same configuration and compute the delta."""
    target = target.resolve()
    repo = repo_toplevel(target)
    prefix = target.relative_to(repo.resolve()).as_posix()
    prefix = "" if prefix == "." else prefix
    commit = resolve_base_commit(repo, base_ref)
    status, renames = changed_paths(repo, commit, prefix)

    with tempfile.TemporaryDirectory(prefix="qeval-base-") as tmp:
        report_progress(f"Extrayendo la base {base_ref} ({commit[:8]})…")
        export_snapshot(repo, commit, Path(tmp))
        base_root = Path(tmp) / prefix if prefix else Path(tmp)
        base_root.mkdir(parents=True, exist_ok=True)
        config, config_source = _check_config(target, base_root, trust_head_config)
        ignore_root = target if trust_head_config else base_root
        options = {"selected_pillars": selected_pillars, "qevalignore_patterns": read_ignore_file(ignore_root / ".qevalignore")}
        report_progress("[1/2] Analizando la base")
        base_report, _, base_ctx = run_scan_with_context(base_root, ScanOptions(config=copy.deepcopy(config), **options))
        report_progress("[2/2] Analizando el árbol de trabajo")
        head_report, _, head_ctx = run_scan_with_context(target, ScanOptions(config=copy.deepcopy(config), **options))
        delta = diff_findings(report_findings(base_report), report_findings(head_report), renames)
        tamper = detect_tampering(base_ctx, head_ctx, status, renames)

    cov = coverage or CoverageOptions()
    if cov.enabled:
        report_progress("Midiendo la cobertura de las líneas cambiadas…")
    diff_cov, cov_findings = (
        evaluate_change_coverage(target, commit, head_ctx, config, cov.run_tests, cov.report) if cov.enabled else (None, [])
    )
    return CheckResult(
        base_ref=base_ref, base_commit=commit, base_report=base_report, head_report=head_report,
        delta=delta, tamper=tamper, changed_files=status, config_source=config_source, fail_on=fail_on,
        coverage=diff_cov, coverage_findings=cov_findings,
    )


# --- Rendering -------------------------------------------------------------------------------


def _sorted(findings: list[Finding]) -> list[Finding]:
    """Order findings by severity, then location."""
    return sorted(findings, key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.file_path, f.line_start))


def _finding_lines(finding: Finding, detail: str = "") -> list[str]:
    """Render one finding as three compact lines (location, explanation, fix)."""
    suffix = f" ({detail})" if detail else ""
    return [
        f"  [{SHORT_SEVERITY[finding.severity]}] {finding.rule_id} {finding.file_path}:{finding.line_start} — {finding.title}{suffix}",
        f"         {finding.message}",
        f"         → {finding.recommendation}",
    ]


def _section(title: str, findings: list[Finding]) -> list[str]:
    """Render a titled block with findings of MEDIUM or above, summarizing the rest."""
    if not findings:
        return []
    shown = [f for f in _sorted(findings) if SEVERITY_ORDER.get(f.severity, 9) <= SEVERITY_ORDER[Severity.MEDIUM]]
    lines = ["", f"{title} ({len(findings)})"]
    for finding in shown:
        lines.extend(_finding_lines(finding))
    hidden = len(findings) - len(shown)
    if hidden:
        lines.append(f"  … y {hidden} de severidad LOW/INFO (usa --format json para verlos).")
    return lines


def _score_line(base: EvaluationReport, head: EvaluationReport) -> str:
    """Render the global score change plus pillars that moved."""
    before, after = base.summary.global_score, head.summary.global_score
    moved = [
        f"{name} {base.pillars[name].score:.1f}→{res.score:.1f}"
        for name, res in head.pillars.items()
        if name in base.pillars and abs(res.score - base.pillars[name].score) >= 0.1
    ]
    pillars = f"  [{' · '.join(moved)}]" if moved else ""
    return f"Score global: {before:.1f} → {after:.1f} ({after - before:+.1f}){pillars}"


def render_check_text(result: CheckResult) -> str:
    """Render a compact, agent-friendly text report of a check result."""
    verdict = "OK" if result.passed else f"FALLA — {len(result.blocking)} hallazgo(s) ≥ {result.fail_on.upper()}"
    lines = [
        f"qeval check · base {result.base_ref} ({result.base_commit[:8]}) → árbol de trabajo · config: {result.config_source}",
        f"Resultado: {verdict}",
        _score_line(result.base_report, result.head_report),
        f"Archivos cambiados: {len(result.changed_files)}",
    ]
    if result.coverage is not None:
        lines.append(result.coverage.summary())
    lines.extend(_section("SEÑALES DE MANIPULACIÓN", result.tamper))
    lines.extend(_section("COBERTURA DEL CAMBIO", result.coverage_findings))
    lines.extend(_section("HALLAZGOS NUEVOS", result.delta.new))
    if result.delta.worsened:
        lines.extend(["", f"EMPEORADOS ({len(result.delta.worsened)})"])
        for before, after in sorted(result.delta.worsened, key=lambda pair: SEVERITY_ORDER.get(pair[1].severity, 9)):
            lines.extend(_finding_lines(after, f"{before.measured_value} → {after.measured_value}"))
    lines.extend(["", f"Corregidos: {len(result.delta.fixed)} · Preexistentes sin cambios: {result.delta.unchanged} (no se muestran)"])
    return "\n".join(lines)


def render_check(result: CheckResult, fmt: str) -> str:
    """Render a check result as `terminal` text or `json`."""
    if fmt == "json":
        return json.dumps(result.to_dict(), indent=2, ensure_ascii=False)
    return render_check_text(result)


# --- CLI handler -----------------------------------------------------------------------------


def configure_check_subparser(subparsers: Any) -> None:
    """Register the `qeval check` subcommand."""
    cmd = subparsers.add_parser(
        "check",
        help="Compara el árbol de trabajo con una base git y reporta lo que empeora (gate para agentes).",
    )
    cmd.add_argument("path", nargs="?", default=".", help="Ruta del proyecto dentro de un repositorio git (default: .)")
    cmd.add_argument("--base", default="HEAD", help="Revisión base: HEAD (cambios sin commitear, default) o una rama como main (PR)")
    cmd.add_argument("--fail-on", choices=("critical", "high", "medium", "low", "never"), default="high", help="Severidad mínima que hace fallar el check")
    cmd.add_argument("-f", "--format", choices=("terminal", "json"), default="terminal", help="Formato de salida")
    cmd.add_argument("-o", "--output", type=Path, default=None, help="Archivo donde guardar el resultado")
    cmd.add_argument("-p", "--pillars", default=None, help="Pilares separados por comas")
    cmd.add_argument("--trust-head-config", action="store_true", help="Usa `.qeval.toml`/`.qevalignore` del árbol de trabajo en vez de la base")
    cmd.add_argument("--run-tests", action="store_true", help="Ejecuta los tests con cobertura antes de medir las líneas cambiadas")
    cmd.add_argument("--coverage", type=Path, default=None, help="Reporte de cobertura por línea a usar (coverage.xml, lcov.info, coverage.json, coverage-final.json)")
    cmd.add_argument("--no-coverage", action="store_true", help="No mide la cobertura de las líneas cambiadas")
    cmd.add_argument("--hook", action="store_true", help="Modo hook Stop de Claude Code: lee JSON por stdin; si falla, escribe en stderr y sale con 2")


def _read_hook_input() -> dict[str, Any]:
    """Read the JSON payload a Claude Code hook receives on stdin (empty when interactive)."""
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _emit(rendered: str, output: Path | None, stream: Any) -> None:
    """Write the rendered result to a file or a stream."""
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered, file=stream)


def handle_check_command(args: argparse.Namespace, selected_pillars: list[str] | None) -> int:
    """Execute `qeval check`; exit 0 pass, 1 fail, 2 error (hook mode: 2 blocks the agent)."""
    hook_input = _read_hook_input() if args.hook else {}
    if hook_input.get("stop_hook_active"):
        return 0  # the agent already got one blocking report this turn: do not loop
    use_hook_cwd = args.hook and args.path == "." and bool(hook_input.get("cwd"))
    target = Path(hook_input["cwd"]) if use_hook_cwd else Path(args.path)
    try:
        result = run_check(target, args.base, args.fail_on, args.trust_head_config, selected_pillars, _coverage_options(args))
    except (GitError, ConfigError, ValueError) as exc:
        return _report_check_error(exc, args.hook)
    rendered = render_check(result, args.format)
    if args.hook:
        return _finish_hook(result, rendered)
    _emit(rendered, args.output, sys.stdout)
    return 0 if result.passed else 1


def _coverage_options(args: argparse.Namespace) -> CoverageOptions:
    """Build coverage options from CLI flags (absent flags keep the defaults)."""
    report = getattr(args, "coverage", None)
    return CoverageOptions(
        run_tests=bool(getattr(args, "run_tests", False)),
        report=report.resolve() if report is not None else None,
        enabled=not getattr(args, "no_coverage", False),
    )


def _report_check_error(exc: Exception, hook: bool) -> int:
    """Report a check that could not run: never block an agent for an environment problem."""
    if hook:
        print(f"qeval check omitido: {exc}")
        return 0
    print(f"Error: {exc}", file=sys.stderr)
    return 2


def _finish_hook(result: CheckResult, rendered: str) -> int:
    """Hook exit protocol: 0 lets the agent stop, 2 blocks it and feeds stderr back."""
    if result.passed:
        return 0
    print(f"{rendered}\n\n{HOOK_INSTRUCTION}", file=sys.stderr)
    return 2
