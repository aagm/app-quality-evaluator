"""JSON and Markdown report formatters."""

from __future__ import annotations

from qeval.models import EvaluationReport, SEVERITY_ORDER
from qeval.reporters.terminal import BaseReporter, PILLAR_LABELS


class JsonReporter(BaseReporter):
    """Exports the complete `EvaluationReport` adhering to the JSON schema."""

    def render(self, report: EvaluationReport, verbose: bool = False) -> str:
        """Return formatted JSON output."""
        return report.to_json(indent=2)


class MarkdownReporter(BaseReporter):
    """Exports `EvaluationReport` as GitHub-flavored Markdown for PRs and docs."""

    def _render_findings_section(self, report: EvaluationReport, verbose: bool) -> list[str]:
        """Render Markdown bullet list of findings ordered by severity."""
        all_findings = [f for res in report.pillars.values() for f in res.findings]
        all_findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.file_path, f.line_start))
        selected = all_findings if verbose else all_findings[:25]

        lines = ["## Hallazgos Prioritarios", ""]
        if not selected:
            lines.append("_Sin hallazgos reportados._")
            return lines
        for item in selected:
            lines.append(
                f"- **[{item.severity.value}] `{item.rule_id}`** ({item.file_path}:{item.line_start}): "
                f"{item.title} — {item.message}"
            )
        return lines

    def _render_debt_section(self, report: EvaluationReport) -> list[str]:
        """Render SQALE technical debt summary and Git churn hotspots in Markdown."""
        debt = report.summary.technical_debt
        if debt is None:
            return []

        lines = [
            "## Deuda Técnica (SQALE + Git Churn)",
            "",
            f"- **Principal de Remediación:** {debt.total_hours:.1f} horas ({debt.total_days:.1f} días persona, {debt.total_minutes} min)",
            f"- **Technical Debt Ratio (TDR):** {debt.tdr_percent:.2f}% (**Rating SQALE:** `{debt.sqale_rating}`)",
            f"- **Coste de Desarrollo Estimado:** {debt.dev_cost_hours:.1f} horas",
            f"- **Historial Git (180 días):** {'Disponible' if debt.git_available else 'No disponible'}",
            "",
        ]
        if debt.hotspots:
            lines.extend([
                "### Top Hotspots (Deuda x Churn)",
                "",
                "| Archivo | Deuda (h) | Hallazgos | Commits (180d) | Interés | Reglas |",
                "| :--- | :---: | :---: | :---: | :---: | :--- |",
            ])
            for item in debt.hotspots[:10]:
                rules = ", ".join(item.top_rules)
                lines.append(
                    f"| `{item.file_path}` | {item.debt_hours:.1f} | {item.findings_count} | "
                    f"{item.git_commits_180d} | {item.interest_score:.0f} | {rules} |"
                )
            lines.append("")
        return lines

    def render(self, report: EvaluationReport, verbose: bool = False) -> str:
        """Render summary, pillar table, SQALE debt section, and findings in Markdown."""
        proj = report.project
        summary = report.summary
        verdict = "PASSED" if summary.quality_gate_passed else "FAILED"

        lines: list[str] = [
            f"# Code Quality Report: `{proj.name}`",
            "",
            f"- **Global Quality Score:** **{summary.global_score:.1f} / 100** (Grado **{summary.grade}**)",
            f"- **Quality Gate:** **{verdict}**",
            f"- **Lenguajes:** {', '.join(proj.languages) or 'N/A'}",
            (
                f"- **Archivos analizados:** {proj.files_scanned.get('source', 0)} fuente, "
                f"{proj.files_scanned.get('test', 0)} tests, {proj.files_scanned.get('config', 0)} config "
                f"({proj.total_sloc} SLOC)"
                + (f"; {proj.files_scanned['generated']} generados omitidos" if proj.files_scanned.get("generated") else "")
            ),
            "",
        ]
        if summary.gate_failures:
            lines.append("## Fallos del Quality Gate")
            lines.extend(f"- {failure}" for failure in summary.gate_failures)
            lines.append("")

        lines.extend(["## Desglose por Pilares", "", "| Pilar | Peso | Score | Hallazgos |", "| :--- | :---: | :---: | :---: |"])
        for pillar_id, res in report.pillars.items():
            label = PILLAR_LABELS.get(pillar_id, pillar_id)
            lines.append(f"| {label} | {res.weight * 100:.0f}% | {res.score:.1f} | {len(res.findings)} |")
        lines.append("")
        lines.extend(self._render_debt_section(report))
        lines.extend(self._render_findings_section(report, verbose))
        return "\n".join(lines)
