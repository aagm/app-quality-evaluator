"""JSON reporter export helper and reporter factory."""

from __future__ import annotations

from qeval.reporters.markdown_reporter import JsonReporter, MarkdownReporter
from qeval.reporters.terminal import BaseReporter, TerminalReporter


def get_reporter(fmt: str) -> BaseReporter:
    """Return a reporter instance for `terminal`, `json`, or `markdown`."""
    normalized = fmt.lower().strip()
    if normalized == "json":
        return JsonReporter()
    if normalized in ("markdown", "md"):
        return MarkdownReporter()
    return TerminalReporter()


__all__ = [
    "BaseReporter",
    "JsonReporter",
    "MarkdownReporter",
    "TerminalReporter",
    "get_reporter",
]
