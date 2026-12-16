"""The `--ai` semantic review can run on Gemini or Claude (provider selection and the Claude backend)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from qeval.ai.semantic_analyzer import AIAnalyzerError, AISemanticAnalyzer
from qeval.config import DEFAULT_AI_MODEL, DEFAULT_CLAUDE_MODEL, ConfigError, load_config, resolve_ai_settings
from qeval.models import PillarRawResult, Severity
from qeval.parsers import build_project_context
from qeval.pipeline import ScanOptions, run_scan_pipeline
from qeval.scanner import scan_project

FINDING = {
    "rule_id": "OVER-AI", "severity": "HIGH", "title": "Fachada redundante",
    "message": "Service solo delega en Repo.", "file_path": "svc.py", "line_start": 3, "line_end": 4,
    "recommendation": "Llama a Repo directamente.",
}


class FakeClaudeClient:
    """Records the request and answers like the Messages API (beta and plain endpoints)."""

    def __init__(self, stop_reason: str = "end_turn", text: str | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        answer = text if text is not None else json.dumps({"findings": [FINDING]})
        response = SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=answer)])

        def endpoint(name: str) -> SimpleNamespace:
            def create(**kwargs: object) -> SimpleNamespace:
                self.calls.append((name, kwargs))
                return response
            return SimpleNamespace(create=create)

        self.messages = endpoint("messages")
        self.beta = SimpleNamespace(messages=endpoint("beta.messages"))


class ProviderResolutionTestCase(unittest.TestCase):
    """Choosing the provider and its default model."""

    def test_resolve_ai_settings(self) -> None:
        self.assertEqual(resolve_ai_settings(None, None), ("gemini", DEFAULT_AI_MODEL, None))
        self.assertEqual(resolve_ai_settings("claude", None), ("claude", DEFAULT_CLAUDE_MODEL, None))
        self.assertEqual(resolve_ai_settings("claude", DEFAULT_AI_MODEL), ("claude", DEFAULT_CLAUDE_MODEL, None))
        self.assertEqual(resolve_ai_settings("gemini", "claude-sonnet-5-5"), ("claude", "claude-sonnet-5-5", None))
        provider, model, notice = resolve_ai_settings("claude", "gemini-4-carbon")
        self.assertEqual((provider, model), ("claude", DEFAULT_CLAUDE_MODEL))
        self.assertIn("gemini-4-carbon", notice)
        with self.assertRaises(ConfigError):
            resolve_ai_settings("openai", None)

    def test_provider_from_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".qeval.toml").write_text('[ai]\nprovider = "claude"\n', encoding="utf-8")
            cfg = load_config(root)
            self.assertEqual((cfg.ai.provider, cfg.ai.model), ("claude", DEFAULT_CLAUDE_MODEL))
            (root / ".qeval.toml").write_text('[ai]\nprovider = "mistral"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(root)


class ClaudeBackendTestCase(unittest.TestCase):
    """The Claude backend requests JSON-schema output and maps answers/errors to findings."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        (root / "svc.py").write_text('"""Service."""\n\ndef work(x: int) -> int:\n    return x\n', encoding="utf-8")
        self.root = root
        self.ctx = build_project_context(scan_project(root), load_config(root))
        self.raw = {"complexity": PillarRawResult(pillar="complexity")}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_claude_findings_and_request_shape(self) -> None:
        client = FakeClaudeClient()
        findings = AISemanticAnalyzer(DEFAULT_CLAUDE_MODEL, "claude").analyze(self.ctx, self.raw, client=client)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, Severity.HIGH)
        self.assertEqual(findings[0].title, "[AI] Fachada redundante")
        self.assertEqual(findings[0].source, "ai")

        endpoint, kwargs = client.calls[0]
        self.assertEqual(endpoint, "beta.messages")
        self.assertEqual(kwargs["model"], "claude-opus-5-5")
        self.assertEqual(kwargs["fallbacks"], "default")
        self.assertEqual(kwargs["betas"], ["server-side-fallback-2026-07-01"])
        self.assertEqual(kwargs["output_config"]["effort"], "high")
        self.assertEqual(kwargs["output_config"]["format"]["type"], "json_schema")
        self.assertNotIn("thinking", kwargs)
        self.assertIn("svc.py", kwargs["messages"][0]["content"])

    def test_model_without_server_fallback_uses_plain_endpoint(self) -> None:
        client = FakeClaudeClient()
        AISemanticAnalyzer("claude-haiku-5-5", "claude").analyze(self.ctx, self.raw, client=client)
        endpoint, kwargs = client.calls[0]
        self.assertEqual(endpoint, "messages")
        self.assertNotIn("fallbacks", kwargs)

    def test_refusal_and_bad_json_are_errors(self) -> None:
        analyzer = AISemanticAnalyzer(DEFAULT_CLAUDE_MODEL, "claude")
        with self.assertRaisesRegex(AIAnalyzerError, "refusal"):
            analyzer.analyze(self.ctx, self.raw, client=FakeClaudeClient(stop_reason="refusal", text=""))
        with self.assertRaisesRegex(AIAnalyzerError, "JSON"):
            analyzer.analyze(self.ctx, self.raw, client=FakeClaudeClient(text="no es json"))

    def test_pipeline_with_claude_provider(self) -> None:
        report, warnings = run_scan_pipeline(
            self.root, ScanOptions(enable_ai=True, ai_provider="claude", ai_client=FakeClaudeClient())
        )
        ai = [f for f in report.pillars["complexity"].findings if f.rule_id == "OVER-AI"]
        self.assertEqual(len(ai), 1, warnings)


if __name__ == "__main__":
    unittest.main()
