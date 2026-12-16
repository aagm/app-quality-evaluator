"""Optional LLM semantic analyzer (Gemini or Claude) for `OVER-AI` architectural review."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from qeval.config import resolve_ai_settings
from qeval.evaluators.base import build_ignore_lookup
from qeval.models import Finding, PillarRawResult, Severity
from qeval.parsers.base import ProjectContext

JSON_ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)


class AIAnalyzerError(RuntimeError):
    """Raised when `--ai` is requested but the Gemini/Claude client or response fails."""


def _collect_suspicious_abstractions(context: ProjectContext) -> list[dict[str, Any]]:
    """Gather abstract classes, interfaces, and pass-through wrappers for LLM review."""
    abstractions: list[dict[str, Any]] = []
    for mod in context.source_modules:
        for cls in mod.classes:
            if cls.is_abstract or cls.is_interface or cls.is_pass_through:
                abstractions.append(
                    {
                        "file": mod.rel_path,
                        "name": cls.name,
                        "bases": cls.bases,
                        "abstract": cls.is_abstract,
                        "interface": cls.is_interface,
                        "pass_through": cls.is_pass_through,
                        "methods": [m.name for m in cls.methods],
                    }
                )
    return abstractions[:25]


def _collect_hotspots(context: ProjectContext, max_hotspots: int) -> list[dict[str, Any]]:
    """Extract top-N complex/long functions with short source snippets."""
    candidates = [
        (fn.cyclomatic, fn.sloc, mod.rel_path, fn.qualname, fn.line_start, fn.line_end)
        for mod in context.source_modules
        for fn in mod.functions
    ]
    candidates.sort(reverse=True)

    hotspots: list[dict[str, Any]] = []
    for cc, sloc, rel_path, qualname, start, end in candidates[:max_hotspots]:
        mod = context.all_modules_by_path.get(rel_path)
        snippet = ""
        if mod is not None:
            snippet = "\n".join(mod.file.lines[max(0, start - 1) : min(len(mod.file.lines), start + 34)])
        hotspots.append(
            {
                "file": rel_path,
                "function": qualname,
                "line_start": start,
                "line_end": end,
                "cyclomatic": cc,
                "sloc": sloc,
                "snippet": snippet,
            }
        )
    return hotspots


def build_semantic_summary_payload(
    context: ProjectContext,
    raw_results: dict[str, PillarRawResult],
) -> dict[str, Any]:
    """Build a compact structural digest (graph + abstractions + hotspots) for LLM review."""
    comp_res = raw_results.get("complexity")
    graph = comp_res.dependency_graph if comp_res else None
    return {
        "project": context.config.project_name,
        "type": context.config.project_type,
        "languages": context.scan_result.detected_languages,
        "total_sloc": sum(m.sloc for m in context.source_modules),
        "dependency_graph": graph.to_dict() if graph else {},
        "suspicious_abstractions": _collect_suspicious_abstractions(context),
        "hotspots": _collect_hotspots(context, max(1, context.config.ai.max_hotspots)),
    }


def _build_prompt(payload: dict[str, Any]) -> str:
    """Create the prompt asking the model to return JSON findings for semantic over-engineering."""
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    return (
        "Eres un arquitecto de software pragmático realizando una auditoría de sobre-ingeniería "
        "y acoplamiento semántico.\n"
        "Analiza el siguiente resumen estructural (no inventes archivos ni líneas fuera del JSON):\n"
        f"{serialized}\n\n"
        "Devuelve ÚNICAMENTE un array JSON válido de hallazgos (máximo 5, [] si no hay problemas). "
        "Cada objeto debe tener las claves exactas: "
        '`rule_id` ("OVER-AI"), `severity` ("HIGH"|"MEDIUM"|"LOW"), `title`, `message`, '
        '`file_path`, `line_start` (int), `line_end` (int), `recommendation`.'
    )


def _parse_ai_findings(raw_text: str) -> list[Finding]:
    """Parse the model's JSON output into validated `Finding` objects."""
    match = JSON_ARRAY_RE.search(raw_text.strip())
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []

    findings: list[Finding] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sev_raw = str(item.get("severity", "MEDIUM")).upper()
        severity = Severity[sev_raw] if sev_raw in Severity.__members__ else Severity.MEDIUM
        title = str(item.get("title", "Sobre-ingeniería semántica detectada"))
        if not title.startswith("[AI]"):
            title = f"[AI] {title}"
        findings.append(
            Finding(
                rule_id="OVER-AI",
                pillar="complexity",
                severity=severity,
                title=title,
                message=str(item.get("message", "")),
                file_path=str(item.get("file_path", ".")),
                line_start=int(item.get("line_start", 1) or 1),
                line_end=int(item.get("line_end", item.get("line_start", 1)) or 1),
                recommendation=str(item.get("recommendation", "Simplifica las abstracciones redundantes.")),
                source="ai",
            )
        )
    return findings


def _create_default_genai_client() -> Any:
    """Instantiate `google.genai.Client()` when `google-genai` and `GEMINI_API_KEY` are available."""
    if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"):
        raise AIAnalyzerError(
            "Falta `GEMINI_API_KEY` en el entorno para ejecutar el análisis semántico `--ai`."
        )
    try:
        from google import genai  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AIAnalyzerError(
            "El paquete `google-genai` no está instalado. Instálalo con `pip install google-genai>=3.2.0`."
        ) from exc
    return genai.Client()


def _gemini_complete(client: Any, model: str, prompt: str) -> str:
    """Ask Gemini (`google-genai` Interactions API) and return its raw text answer."""
    active_client = client if client is not None else _create_default_genai_client()
    try:
        interaction = active_client.interactions.create(model=model, input=prompt)
    except Exception as exc:  # noqa: BLE001
        raise AIAnalyzerError(f"Error consultando Gemini ({model}): {exc}") from exc
    return getattr(interaction, "output_text", None) or ""


def _claude_complete(client: Any, model: str, prompt: str) -> str:
    """Ask Claude (Anthropic SDK, JSON-schema output) and return the findings as a JSON array."""
    from qeval.ai.claude_backend import ClaudeBackendError, claude_complete, create_default_client

    try:
        active_client = client if client is not None else create_default_client()
        return claude_complete(active_client, model, prompt)
    except ClaudeBackendError as exc:
        raise AIAnalyzerError(f"Error consultando Claude ({model}): {exc}") from exc


PROVIDER_BACKENDS = {"gemini": _gemini_complete, "claude": _claude_complete}
PROVIDER_LABELS = {"gemini": "Gemini", "claude": "Claude"}


class AISemanticAnalyzer:
    """Optional semantic analyzer backed by Gemini (`google-genai`) or Claude (`anthropic`)."""

    def __init__(self, model: str, provider: str = "gemini") -> None:
        self.provider, self.model, self.deprecation_notice = resolve_ai_settings(provider, model)

    def analyze(
        self,
        context: ProjectContext,
        raw_results: dict[str, PillarRawResult],
        client: Any | None = None,
    ) -> list[Finding]:
        """Run semantic analysis over compact structural summaries and return `OVER-AI` findings."""
        prompt = _build_prompt(build_semantic_summary_payload(context, raw_results))
        raw_text = PROVIDER_BACKENDS[self.provider](client, self.model, prompt)
        findings = _parse_ai_findings(raw_text)
        ignore_lookup = build_ignore_lookup(context)
        return [
            f
            for f in findings
            if "OVER-AI" not in context.config.ignore_rules
            and "OVER-AI" not in ignore_lookup.get(f.file_path, {}).get(f.line_start, set())
        ]
