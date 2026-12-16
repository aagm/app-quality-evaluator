"""Terminal report renderer matching the SPEC visual dashboard layout."""

from __future__ import annotations

from abc import ABC, abstractmethod
import sys

from qeval.models import EvaluationReport, Finding, SEVERITY_ORDER, Severity

PILLAR_LABELS: dict[str, str] = {
    "maintainability": "Mantenibilidad",
    "complexity": "Complejidad y Arquitectura",
    "tests": "Cobertura y Tests",
    "security": "Seguridad",
}

ANSI_RESET = "\033[0m"
ANSI_BOLD = "\033[1m"
ANSI_DIM = "\033[2m"
ANSI_RED = "\033[31m"
ANSI_GREEN = "\033[32m"
ANSI_YELLOW = "\033[33m"
ANSI_CYAN = "\033[36m"


class BaseReporter(ABC):
    """Abstract base interface for output formatters."""

    @abstractmethod
    def render(self, report: EvaluationReport, verbose: bool = False) -> str:
        """Render `EvaluationReport` into a formatted string."""


def _severity_badge(sev: Severity, color: bool) -> str:
    """Format a compact fixed-width severity tag."""
    short = {
        Severity.CRITICAL: "CRIT",
        Severity.HIGH: "HIGH",
        Severity.MEDIUM: "MED ",
        Severity.LOW: "LOW ",
        Severity.INFO: "INFO",
    }[sev]
    if not color:
        return f"[{short}]"
    palette = {
        Severity.CRITICAL: ANSI_RED + ANSI_BOLD,
        Severity.HIGH: ANSI_RED,
        Severity.MEDIUM: ANSI_YELLOW,
        Severity.LOW: ANSI_CYAN,
        Severity.INFO: ANSI_DIM,
    }
    return f"{palette[sev]}[{short}]{ANSI_RESET}"


def _progress_bar(score: float, width: int = 20) -> str:
    """Render a Unicode progress bar for a `[0, 100]` score."""
    filled = max(0, min(width, round((score / 100.0) * width)))
    return ("█" * filled) + ("░" * (width - filled))


def _pillar_status(score: float, findings: list[Finding], is_na: bool = False) -> str:
    """Determine pillar status badge (`PASS`, `WARN`, `FAIL`, or `N/A`)."""
    if is_na:
        return "N/A"
    if any(f.severity == Severity.CRITICAL for f in findings) or score < 50.0:
        return "FAIL"
    return "WARN" if score < 75.0 else "PASS"


def _suppression_lines(suppressed: dict[str, object]) -> list[str]:
    """Render how many findings were hidden by `qeval:ignore` or `[scan].ignore_rules`."""
    if not suppressed.get("total"):
        return []
    by_rule = suppressed.get("by_rule", {})
    rules = ", ".join(f"{rule}×{count}" for rule, count in by_rule.items()) if isinstance(by_rule, dict) else ""
    return [
        f"│ Hallazgos suprimidos: {suppressed['total']} "
        f"(inline: {suppressed.get('inline', 0)}, config: {suppressed.get('config', 0)}) · {rules}"
    ]


class TerminalReporter(BaseReporter):
    """Formats `EvaluationReport` as a structured terminal report with Unicode boxes."""

    def __init__(self, use_color: bool | None = None) -> None:
        self.use_color = sys.stdout.isatty() if use_color is None else use_color

    def _c(self, code: str, text: str) -> str:
        return f"{code}{text}{ANSI_RESET}" if self.use_color else text

    def _render_header(self, report: EvaluationReport) -> list[str]:
        """Render the project metadata box and global quality score bar."""
        proj = report.project
        summary = report.summary
        if proj.language_breakdown:
            langs = ", ".join(f"{lang.title()} ({pct:.0f}%)" for lang, pct in proj.language_breakdown.items())
        else:
            langs = ", ".join(proj.languages) or "Ninguno"

        gate_text = (
            self._c(ANSI_GREEN + ANSI_BOLD, "PASSED")
            if summary.quality_gate_passed
            else self._c(ANSI_RED + ANSI_BOLD, "FAILED")
        )
        lines = [
            "╭────────────────────────── qeval · Code Quality Report ──────────────────────────╮",
            f"│ Proyecto: {proj.name} ({proj.root_path})",
            (
                f"│ Lenguajes: {langs} · {proj.files_scanned.get('source', 0)} fuente · "
                f"{proj.files_scanned.get('test', 0)} tests · {proj.total_sloc:,} SLOC"
                + (f" · {proj.files_scanned['generated']} generados omitidos" if proj.files_scanned.get("generated") else "")
            ),
            f"│ Quality Gate: {gate_text}",
        ]
        for failure in summary.gate_failures:
            lines.append(f"│   └─ {self._c(ANSI_RED, failure)}")
        lines.extend(_suppression_lines(summary.suppressed or {}))
        lines.append("╰─────────────────────────────────────────────────────────────────────────────────╯")
        lines.append("")

        if summary.grade == "N/A":
            grade_color = ANSI_CYAN
        elif summary.grade in ("A", "B"):
            grade_color = ANSI_GREEN
        elif summary.grade == "C":
            grade_color = ANSI_YELLOW
        else:
            grade_color = ANSI_RED
        lines.append(
            f"  GLOBAL QUALITY SCORE:  {self._c(ANSI_BOLD, f'{summary.global_score:.1f} / 100')}   "
            f"[ Grado: {self._c(grade_color + ANSI_BOLD, summary.grade)} ]   {_progress_bar(summary.global_score)}"
        )
        lines.append("")
        return lines

    def _render_pillars_table(self, report: EvaluationReport) -> list[str]:
        """Render the per-pillar scores and severity count breakdown."""
        is_na = report.summary.grade == "N/A"
        lines = [
            "╭─ Desglose por Pilares ──────────────────────────────────────────────────────────╮",
            "│ Pilar                       Peso    Score   Estado   Crit  High  Med   Low      │",
            "│ ─────────────────────────────────────────────────────────────────────────────── │",
        ]
        for pillar_id, res in report.pillars.items():
            label = PILLAR_LABELS.get(pillar_id, pillar_id).ljust(26)
            weight_str = f"{res.weight * 100:3.0f}%".rjust(4)
            score_str = "  N/A ".rjust(6) if is_na else f"{res.score:5.1f}".rjust(6)
            status = _pillar_status(res.score, res.findings, is_na=is_na).ljust(6)
            counts = [sum(1 for f in res.findings if f.severity == sev) for sev in (
                Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM, Severity.LOW
            )]
            lines.append(
                f"│ {label}  {weight_str}   {score_str}   {status}  "
                f"{counts[0]:4d}  {counts[1]:4d}  {counts[2]:4d}  {counts[3]:4d}      │"
            )
        lines.append("╰─────────────────────────────────────────────────────────────────────────────────╯")
        lines.append("")
        return lines

    def _format_finding_lines(self, item: Finding) -> list[str]:
        """Format a single finding block for terminal display."""
        badge = _severity_badge(item.severity, self.use_color)
        block = [
            f"│ {badge} {item.rule_id:<8} {item.title}",
            f"│   └─ {item.file_path}:{item.line_start} — {item.message}",
        ]
        if item.recommendation:
            block.append(f"│   └─ Fix: {item.recommendation}")
        return block

    def _render_findings(self, report: EvaluationReport, verbose: bool) -> list[str]:
        """Render prioritized or complete findings list."""
        all_findings = [f for res in report.pillars.values() for f in res.findings]
        all_findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.file_path, f.line_start))
        priority_sevs = (Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM)
        shown = all_findings if verbose else [f for f in all_findings if f.severity in priority_sevs][:12]

        title = "Todos los Hallazgos" if verbose else "Top Hallazgos Prioritarios"
        lines = [f"╭─ {title} ───────────────────────────────────────────────────╮"]
        if not shown:
            lines.append("│ Sin hallazgos críticos, altos ni medios. ¡Buen trabajo!                         │")
        else:
            for item in shown:
                lines.extend(self._format_finding_lines(item))
        lines.append("╰─────────────────────────────────────────────────────────────────────────────────╯")

        if len(all_findings) > len(shown):
            lines.append(
                f"Tip: Ejecuta `qeval scan . -v` para ver los {len(all_findings)} hallazgos completos "
                "o `--ai` para auditoría semántica."
            )
        return lines

    def _render_technical_debt(self, report: EvaluationReport) -> list[str]:
        """Render SQALE technical debt principal, TDR%, and top Git churn hotspots."""
        debt = report.summary.technical_debt
        if debt is None:
            return []

        lines = [
            "╭─ Deuda Técnica (SQALE + Git Churn) ─────────────────────────────────────────────╮",
            (
                f"│ Principal: {debt.total_hours:.1f}h ({debt.total_days:.1f} días @ 8h, {debt.total_minutes}m)  |  "
                f"TDR: {debt.tdr_percent:.2f}%  |  Rating SQALE: {debt.sqale_rating}"
            ),
        ]
        pillar_parts = [
            f"{PILLAR_LABELS.get(pid, pid).split()[0]}: {hrs:.1f}h"
            for pid, hrs in debt.by_pillar_hours.items()
        ]
        if pillar_parts:
            lines.append("│ Por pilar: " + " · ".join(pillar_parts))

        churn_note = "con historial Git 180d" if debt.git_available else "sin historial Git (solo principal)"
        lines.append(f"│ Top Hotspots ({churn_note}):")
        if not debt.hotspots:
            lines.append("│   Sin deuda localizada por archivo.")
        else:
            for item in debt.hotspots[:5]:
                rules = ", ".join(item.top_rules) or "N/A"
                lines.append(
                    f"│   • {item.file_path} — {item.debt_hours:.1f}h ({item.debt_minutes}m) | "
                    f"commits={item.git_commits_180d} | interés={item.interest_score:.0f}"
                )
                lines.append(f"│     └─ {item.findings_count} hallazgos · Top: {rules}")

        lines.append("╰─────────────────────────────────────────────────────────────────────────────────╯")
        lines.append("")
        return lines

    def render(self, report: EvaluationReport, verbose: bool = False) -> str:
        """Render header, global score bar, pillar breakdown table, debt, and findings."""
        sections = (
            self._render_header(report)
            + self._render_pillars_table(report)
            + self._render_technical_debt(report)
            + self._render_findings(report, verbose)
        )
        return "\n".join(sections)
