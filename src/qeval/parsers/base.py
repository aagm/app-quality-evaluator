"""Base parser structures and language normalization helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from qeval.config import QEvalConfig
from qeval.scanner import ScanResult, ScannedFile

SINGLE_LINE_NORM_RE = re.compile(r"\s+")
STRING_LITERAL_RE = re.compile(r'(["\'])(?:\\.|(?!\1).)*\1')


@dataclass
class ParsedFunction:
    """Extracted metrics and structural metadata for a function or method."""

    name: str
    qualname: str
    line_start: int
    line_end: int
    sloc: int
    cyclomatic: int = 1
    cognitive: int = 0
    max_nesting: int = 0
    param_count: int = 0
    typed_params: int = 0
    total_params: int = 0
    has_return_annotation: bool = False
    has_docstring: bool = False
    is_public: bool = True
    is_method: bool = False
    is_abstract: bool = False
    is_pass_through: bool = False
    is_test: bool = False
    is_skipped: bool = False
    is_nested: bool = False
    assertion_count: int = 0
    tautological_assertions: int = 0
    has_sleep_call: bool = False
    mock_count: int = 0


@dataclass
class ParsedClass:
    """Extracted structural metadata for a class or interface."""

    name: str
    line_start: int
    line_end: int
    bases: list[str] = field(default_factory=list)
    is_abstract: bool = False
    is_interface: bool = False
    is_protocol: bool = False
    is_public: bool = True
    has_docstring: bool = False
    methods: list[ParsedFunction] = field(default_factory=list)
    is_pass_through: bool = False
    lcom4: int = 1
    instance_attrs_count: int = 0


@dataclass
class ImportEdge:
    """Represents a module import statement and its resolved internal target."""

    source_module: str
    raw_import: str
    line: int
    target_module: str | None = None


@dataclass
class ParsedModule:
    """Unified intermediate representation for any parsed file."""

    file: ScannedFile
    rel_path: str
    language: str
    category: str
    test_kind: str = "unit"
    loc: int = 0
    sloc: int = 0
    comment_lines: int = 0
    halstead_volume: float = 0.0
    has_module_docstring: bool = False
    functions: list[ParsedFunction] = field(default_factory=list)
    classes: list[ParsedClass] = field(default_factory=list)
    imports: list[ImportEdge] = field(default_factory=list)
    normalized_lines: list[tuple[int, str]] = field(default_factory=list)
    structural_lines: list[tuple[int, str]] = field(default_factory=list)
    defined_private_symbols: list[tuple[str, int]] = field(default_factory=list)
    referenced_symbols: set[str] = field(default_factory=set)
    any_type_count: int = 0
    import_only_lines: int = 0
    parse_error: str | None = None
    parse_error_line: int | None = None
    ast_tree: Any = field(default=None, repr=False, compare=False)


@dataclass
class ProjectContext:
    """Complete parsed context passed to all quality evaluators."""

    root_path: Path
    config: QEvalConfig
    scan_result: ScanResult
    source_modules: list[ParsedModule] = field(default_factory=list)
    test_modules: list[ParsedModule] = field(default_factory=list)
    config_files: list[ScannedFile] = field(default_factory=list)
    all_modules_by_path: dict[str, ParsedModule] = field(default_factory=dict)
    suppressed_findings: list[Any] = field(default_factory=list)


class LanguageParser(ABC):
    """Abstract interface implemented by language-specific parsers."""

    @abstractmethod
    def parse(self, scanned: ScannedFile) -> ParsedModule:
        """Parse a scanned file into a `ParsedModule`."""


def normalize_code_line(line: str) -> str:
    """Normalize whitespace for DRY clone detection."""
    stripped = line.strip()
    if not stripped:
        return ""
    return SINGLE_LINE_NORM_RE.sub(" ", stripped)


def _classify_comment_state(stripped: str, in_block: bool) -> tuple[bool, bool]:
    """Return `(is_comment, next_in_block)` for a non-empty stripped line."""
    if in_block:
        return True, "*/" not in stripped
    if stripped.startswith("/*"):
        return True, "*/" not in stripped[2:]
    return False, False


def compute_generic_normalized_lines(
    lines: list[str],
    comment_prefixes: tuple[str, ...] = ("#", "//"),
) -> tuple[int, int, list[tuple[int, str]]]:
    """Compute SLOC, comment line count, and normalized lines for duplication checks."""
    sloc = 0
    comment_lines = 0
    normalized: list[tuple[int, str]] = []
    in_block = False

    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        is_block_comment, in_block = _classify_comment_state(stripped, in_block)
        if is_block_comment or any(stripped.startswith(prefix) for prefix in comment_prefixes):
            comment_lines += 1
            continue

        sloc += 1
        norm = normalize_code_line(stripped)
        if len(norm) >= 4 and norm not in ("{", "}", "pass", "return"):
            normalized.append((idx, norm))

    return sloc, comment_lines, normalized
