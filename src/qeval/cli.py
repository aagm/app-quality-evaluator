"""Command-line interface (`qeval`) implementing `scan`, `check`, `init`, `rules`, and `explain`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from qeval import __version__
from qeval.check import configure_check_subparser, handle_check_command
from qeval.ai.semantic_analyzer import AIAnalyzerError
from qeval.config import (
    ConfigError,
    AI_PROVIDERS,
    DEFAULT_AI_MODEL,
    DEFAULT_CLAUDE_MODEL,
    VALID_PILLARS,
    generate_default_config_toml,
)
from qeval.evaluators import RULES_CATALOG, ToolExecutionError
from qeval.pipeline import ScanOptions, run_scan_pipeline, run_scan_with_context
from qeval.progress import set_reporter
from qeval.reporters import get_reporter
from qeval.scanner import scan_project

__all__ = ["ScanOptions", "main", "run_scan_pipeline", "run_scan_with_context"]


def _configure_scan_subparser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `qeval scan` arguments."""
    scan_cmd = subparsers.add_parser("scan", help="Evalúa la calidad de un proyecto.")
    scan_cmd.add_argument("path", nargs="?", default=".", help="Ruta raíz del proyecto (default: .)")
    scan_cmd.add_argument("-c", "--config", type=Path, default=None, help="Ruta a archivo .qeval.toml")
    scan_cmd.add_argument(
        "-f",
        "--format",
        choices=("terminal", "json", "markdown"),
        default="terminal",
        help="Formato de salida",
    )
    scan_cmd.add_argument("-o", "--output", type=Path, default=None, help="Archivo donde guardar el reporte")
    scan_cmd.add_argument(
        "-p",
        "--pillars",
        default="",
        help="Subconjunto de pilares separados por coma (maintainability,complexity,tests,security)",
    )
    scan_cmd.add_argument("--fail-under", type=float, default=None, help="Score mínimo para exit code 0")
    scan_cmd.add_argument("--coverage-file", type=Path, default=None, help="Ruta explícita a coverage.xml o lcov.info")
    scan_cmd.add_argument("--run-tests", action="store_true", help="Ejecuta la suite de tests para medir cobertura")
    scan_cmd.add_argument("--ai", action="store_true", help="Activa el análisis semántico opcional (Gemini o Claude)")
    scan_cmd.add_argument(
        "--ai-provider", choices=AI_PROVIDERS, default=None, help="Proveedor de IA para --ai (default: gemini o el de [ai] provider)"
    )
    scan_cmd.add_argument(
        "--ai-model",
        default=None,
        help=f"Modelo para --ai (default: {DEFAULT_AI_MODEL} con Gemini, {DEFAULT_CLAUDE_MODEL} con Claude; un modelo claude-* selecciona Claude)",
    )
    scan_cmd.add_argument(
        "--live-vulns",
        action="store_true",
        help="Consulta vulnerabilidades CVE/GHSA en tiempo real vía API OSV.dev (caché local 24h)",
    )
    scan_cmd.add_argument("-v", "--verbose", action="store_true", help="Muestra todos los hallazgos")
    scan_cmd.add_argument("--no-gate", action="store_true", help="Retorna siempre código 0 aunque falle el gate")
    scan_cmd.add_argument(
        "--strict-tools",
        action="store_true",
        help="Retorna código 3 si falla `--run-tests` o `--ai`",
    )


def _build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for `qeval`."""
    parser = argparse.ArgumentParser(
        prog="qeval",
        description="Evaluador integral de calidad, complejidad, arquitectura, cobertura y seguridad.",
    )
    parser.add_argument("--version", action="version", version=f"qeval {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    _configure_scan_subparser(subparsers)

    init_cmd = subparsers.add_parser("init", help="Genera un `.qeval.toml` inicial para el proyecto.")
    init_cmd.add_argument("path", nargs="?", default=".", help="Ruta del proyecto (default: .)")
    init_cmd.add_argument("--force", action="store_true", help="Sobrescribe `.qeval.toml` si ya existe")

    rules_cmd = subparsers.add_parser("rules", help="Lista el catálogo completo de reglas de evaluación.")
    rules_cmd.add_argument("-p", "--pillar", default=None, help="Filtra reglas por pilar")
    rules_cmd.add_argument("-f", "--format", choices=("terminal", "json"), default="terminal", help="Formato")

    explain_cmd = subparsers.add_parser("explain", help="Muestra detalles y ejemplos de una regla.")
    explain_cmd.add_argument("rule_id", help="Identificador de regla (ej. OVER-001)")

    configure_check_subparser(subparsers)
    return parser


def _parse_pillars_arg(raw_pillars: str) -> list[str]:
    """Validate and split `--pillars` argument."""
    if not raw_pillars.strip():
        return list(VALID_PILLARS)
    selected = [p.strip().lower() for p in raw_pillars.split(",") if p.strip()]
    for pillar in selected:
        if pillar not in VALID_PILLARS:
            raise ConfigError(
                f"Pilar inválido '{pillar}'. Valores válidos: {', '.join(VALID_PILLARS)}"
            )
    return selected


def _handle_scan(args: argparse.Namespace) -> int:
    """Execute `qeval scan` subcommand and return process exit code."""
    target = Path(args.path)
    if not target.exists() or not target.is_dir():
        print(f"Error: La ruta '{target}' no existe o no es un directorio.", file=sys.stderr)
        return 2

    try:
        opts = ScanOptions(
            config_path=args.config,
            selected_pillars=_parse_pillars_arg(args.pillars),
            fail_under=args.fail_under,
            coverage_file=args.coverage_file,
            run_tests=args.run_tests,
            enable_ai=args.ai,
            ai_model=args.ai_model,
            ai_provider=args.ai_provider,
            strict_tools=args.strict_tools,
            live_vulns=args.live_vulns,
        )
        report, warnings = run_scan_pipeline(target, options=opts)
    except ConfigError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 2
    except (ToolExecutionError, AIAnalyzerError) as exc:
        print(f"Error de herramienta externa: {exc}", file=sys.stderr)
        return 3

    for warning in warnings:
        print(f"Aviso: {warning}", file=sys.stderr)

    rendered = get_reporter(args.format).render(report, verbose=args.verbose)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
        print(f"Reporte guardado en {args.output}")
    else:
        print(rendered)

    return 0 if (args.no_gate or report.summary.quality_gate_passed) else 1


def _handle_check(args: argparse.Namespace) -> int:
    """Execute `qeval check` (delta against a git base plus tamper detection)."""
    try:
        pillars = _parse_pillars_arg(args.pillars) if args.pillars else None
    except ConfigError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 2
    return handle_check_command(args, pillars)


def _handle_init(args: argparse.Namespace) -> int:
    """Execute `qeval init` subcommand."""
    target = Path(args.path)
    if not target.exists() or not target.is_dir():
        print(f"Error: El directorio '{target}' no existe.", file=sys.stderr)
        return 2

    cfg_path = target / ".qeval.toml"
    if cfg_path.exists() and not args.force:
        print(f"'{cfg_path}' ya existe. Usa `--force` para sobrescribir.", file=sys.stderr)
        return 2

    scanned = scan_project(target)
    cfg_path.write_text(generate_default_config_toml(target, scanned.detected_languages), encoding="utf-8")
    print(f"Archivo de configuración generado en {cfg_path}")
    return 0


def _handle_rules(args: argparse.Namespace) -> int:
    """Execute `qeval rules` subcommand."""
    rules = list(RULES_CATALOG.values())
    if args.pillar:
        pillar = args.pillar.lower().strip()
        if pillar not in VALID_PILLARS:
            print(f"Pilar inválido '{pillar}'.", file=sys.stderr)
            return 2
        rules = [r for r in rules if r.pillar == pillar]

    if args.format == "json":
        payload = [
            {
                "rule_id": r.rule_id,
                "pillar": r.pillar,
                "default_severity": r.default_severity.value,
                "title": r.title,
                "description": r.description,
                "formula": r.formula,
            }
            for r in rules
        ]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print("ID        | Pilar           | Sev      | Título")
    print("----------+-----------------+----------+---------------------------------------------")
    for r in rules:
        print(f"{r.rule_id:<9} | {r.pillar:<15} | {r.default_severity.value:<8} | {r.title}")
    return 0


def _handle_explain(args: argparse.Namespace) -> int:
    """Execute `qeval explain <RULE_ID>` subcommand."""
    rule_id = args.rule_id.upper().strip()
    spec = RULES_CATALOG.get(rule_id)
    if spec is None:
        print(f"Regla desconocida: '{rule_id}'. Usa `qeval rules` para listar todas.", file=sys.stderr)
        return 2

    print(
        "\n".join(
            [
                f"Regla: {spec.rule_id} — {spec.title}",
                f"Pilar: {spec.pillar} | Severidad por defecto: {spec.default_severity.value}",
                "",
                f"Descripción:\n  {spec.description}",
                "",
                f"Fórmula / Heurística:\n  {spec.formula}",
                "",
                f"Antipatrón (Bad):\n  {spec.bad_example}",
                "",
                f"Recomendación (Good):\n  {spec.good_example}",
                "",
                f"Remediación:\n  {spec.recommendation}",
            ]
        )
    )
    return 0


def _stderr_is_terminal() -> bool:
    """Progress goes to an interactive stderr only: never into pipes, files or hook output."""
    return sys.stderr is not None and sys.stderr.isatty()


def _print_progress(message: str) -> None:
    """Print one progress line to stderr."""
    print(f"· {message}", file=sys.stderr, flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    """Primary CLI entrypoint for `qeval`."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return 0 if code == 0 else 2

    show_progress = args.command in ("scan", "check") and _stderr_is_terminal()
    set_reporter(_print_progress if show_progress else None)
    handlers = {
        "scan": _handle_scan,
        "init": _handle_init,
        "rules": _handle_rules,
        "explain": _handle_explain,
        "check": _handle_check,
    }
    return handlers[args.command](args)
