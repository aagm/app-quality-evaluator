"""Claude backend for the optional `--ai` semantic review, using the official Anthropic SDK."""

from __future__ import annotations

import json
from typing import Any

MAX_TOKENS = 16000
EFFORT = "high"  # architectural review is intelligence-sensitive; Claude Opus 5.5 defaults to "medium"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models whose policy declines can be re-run server-side on Anthropic's recommended fallback model.
FALLBACK_MODELS: frozenset[str] = frozenset(
    {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
)
# Models that predate the `effort` parameter (sending it returns a 400).
NO_EFFORT_PREFIXES: tuple[str, ...] = ("claude-3", "claude-haiku-4", "claude-sonnet-4-5")

FINDINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rule_id": {"type": "string", "enum": ["OVER-AI"]},
                    "severity": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW"]},
                    "title": {"type": "string"},
                    "message": {"type": "string"},
                    "file_path": {"type": "string"},
                    "line_start": {"type": "integer"},
                    "line_end": {"type": "integer"},
                    "recommendation": {"type": "string"},
                },
                "required": [
                    "rule_id", "severity", "title", "message", "file_path", "line_start", "line_end", "recommendation",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}


class ClaudeBackendError(RuntimeError):
    """Raised when the Claude request cannot be made or its answer is unusable."""


def create_default_client() -> Any:
    """Build an `anthropic.Anthropic()` client (credentials: `ant auth login` or `ANTHROPIC_API_KEY`)."""
    try:
        import anthropic
    except ImportError as exc:
        raise ClaudeBackendError(
            "El paquete `anthropic` no está instalado. Instálalo con `uv sync --extra claude`."
        ) from exc
    return anthropic.Anthropic()


def _request_kwargs(model: str, prompt: str) -> dict[str, Any]:
    """Messages API arguments: JSON-schema output, explicit effort and server-side refusal fallback."""
    output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": FINDINGS_SCHEMA}}
    if not model.startswith(NO_EFFORT_PREFIXES):
        output_config["effort"] = EFFORT
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "output_config": output_config,
        "messages": [{"role": "user", "content": prompt}],
    }
    if model in FALLBACK_MODELS:
        kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
    return kwargs


def _send(client: Any, kwargs: dict[str, Any]) -> Any:
    """Send the request (beta endpoint only when a beta feature is used), mapping SDK errors."""
    import anthropic

    endpoint = client.beta.messages if "betas" in kwargs else client.messages
    try:
        return endpoint.create(**kwargs)
    except anthropic.AuthenticationError as exc:
        raise ClaudeBackendError(
            "Credenciales de Claude no válidas o ausentes: ejecuta `ant auth login` o define `ANTHROPIC_API_KEY`."
        ) from exc
    except anthropic.NotFoundError as exc:
        raise ClaudeBackendError(f"Modelo de Claude desconocido: '{kwargs['model']}'.") from exc
    except anthropic.RateLimitError as exc:
        raise ClaudeBackendError("Límite de uso de la API de Claude alcanzado; inténtalo más tarde.") from exc
    except anthropic.APIStatusError as exc:
        raise ClaudeBackendError(f"Error de la API de Claude ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ClaudeBackendError(f"No se pudo conectar con la API de Claude: {exc}") from exc
    except (TypeError, anthropic.CredentialsError) as exc:  # no credentials could be resolved
        raise ClaudeBackendError(
            "No hay credenciales de Claude: ejecuta `ant auth login` o define `ANTHROPIC_API_KEY`."
        ) from exc


def claude_complete(client: Any, model: str, prompt: str) -> str:
    """Ask Claude for the semantic review and return the findings as a JSON array string."""
    response = _send(client, _request_kwargs(model, prompt))
    if response.stop_reason == "refusal":
        raise ClaudeBackendError("Claude declinó la petición (stop_reason: refusal).")
    if response.stop_reason == "max_tokens":
        raise ClaudeBackendError(f"La respuesta de Claude se cortó al llegar a max_tokens ({MAX_TOKENS}).")
    text = next((block.text for block in response.content if block.type == "text"), "")
    try:
        findings = json.loads(text).get("findings", [])
    except (json.JSONDecodeError, AttributeError) as exc:
        raise ClaudeBackendError("Claude devolvió una respuesta que no es el JSON esperado.") from exc
    return json.dumps(findings, ensure_ascii=False)
