"""Shared helpers for the agent-failure rules (`AGENT-*`)."""

from __future__ import annotations

import ast
from pathlib import PurePosixPath

from qeval.models import Finding, Severity
from qeval.parsers.base import ParsedModule

# Example, documentation and fixture trees often hold deliberately incomplete code.
SAMPLE_DIR_NAMES: frozenset[str] = frozenset(
    {"docs", "doc", "docs_src", "examples", "example", "samples", "sample", "fixtures", "fixture",
     "testdata", "test_data", "corpus", "snapshots", "__snapshots__", "outputs"}
)
RULE_PILLARS: dict[str, str] = {"AGENT-006": "tests"}


def is_sample_path(rel_path: str) -> bool:
    """Return True for files under documentation, example, fixture or hidden tooling directories."""
    return any(part.lower() in SAMPLE_DIR_NAMES or part.startswith(".") for part in PurePosixPath(rel_path).parts[:-1])


def agent_finding(rule_id: str, severity: Severity, mod: ParsedModule, line: int, texts: tuple[str, str, str]) -> Finding:
    """Build an agent-rule finding from `(title, message, recommendation)`."""
    title, message, recommendation = texts
    return Finding(
        rule_id=rule_id, pillar=RULE_PILLARS.get(rule_id, "maintainability"), severity=severity, title=title,
        message=message, file_path=mod.rel_path, line_start=line, line_end=line, recommendation=recommendation,
    )


def nested_statements(node: ast.AST) -> list[ast.stmt]:
    """Return statements nested in control-flow blocks (not functions or classes)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return []
    nested: list[ast.stmt] = []
    for attr in ("body", "orelse", "finalbody"):
        value = getattr(node, attr, None)
        if isinstance(value, list):
            nested.extend(v for v in value if isinstance(v, ast.stmt))
    for handler in getattr(node, "handlers", []) or []:
        nested.extend(handler.body)
    for case in getattr(node, "cases", []) or []:
        nested.extend(case.body)
    return nested
