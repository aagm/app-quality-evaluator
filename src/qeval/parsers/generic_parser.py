"""Language-agnostic fallback parser with structural support for Rust and Go."""

from __future__ import annotations

import math
import re

from qeval.parsers.base import (
    ImportEdge,
    LanguageParser,
    ParsedClass,
    ParsedFunction,
    ParsedModule,
    compute_generic_normalized_lines,
)
from qeval.scanner import ScannedFile

FUNC_SIG_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+|public\s+|private\s+|protected\s+)?(?:async\s+)?"
    r"(?:func|fn|def)\s+([A-Za-z_]\w*)\s*\(([^)]*)\)"
)
BRANCH_RE = re.compile(r"\b(?:if|else\s+if|for|while|case|catch|elsif|match)\b|&&|\|\|")
TOKEN_RE = re.compile(r"[A-Za-z_]\w*|\d+|&&|\|\||[+\-*/=<>!?:;.,(){}\[\]]")

RUST_MOD_RE = re.compile(r"^\s*(?:pub\s+)?mod\s+([A-Za-z_]\w*)\s*;")
RUST_USE_BRACED_RE = re.compile(r"^\s*(?:pub\s+)?use\s+(crate::[A-Za-z0-9_:]+)::\{([^}]+)\}\s*;")
RUST_USE_RE = re.compile(r"^\s*(?:pub\s+)?use\s+(crate::[A-Za-z0-9_:]+)\s*;")
RUST_TRAIT_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?trait\s+([A-Za-z_]\w*)")
RUST_STRUCT_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum)\s+([A-Za-z_]\w*)")
RUST_IMPL_FOR_RE = re.compile(
    r"^\s*impl(?:<[^>]+>)?\s+([A-Za-z_][\w:]*)(?:<[^>]+>)?\s+for\s+([A-Za-z_]\w*)"
)

GO_IMPORT_STR_RE = re.compile(r'^\s*(?:import\s+)?(?:[A-Za-z_]\w*\s+)?"([^"]+)"')
GO_INTERFACE_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+interface\s*\{")
GO_STRUCT_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+struct\s*\{")
GHERKIN_SCENARIO_RE = re.compile(
    r"^\s*(?:Scenario Outline|Scenario|Escenario|Esquema del escenario)\s*:\s*(.+)$",
    re.IGNORECASE,
)
GHERKIN_THEN_RE = re.compile(r"^\s*(?:Then|Entonces)\b", re.IGNORECASE)


def _parse_rust_import_line(line: str, idx: int, rel_path: str) -> list[ImportEdge] | None:
    """Parse Rust `mod` or `use crate::...` statements from one source line."""
    if mod_m := RUST_MOD_RE.match(line):
        return [ImportEdge(source_module=rel_path, raw_import=f"mod::{mod_m.group(1)}", line=idx)]
    if braced_m := RUST_USE_BRACED_RE.match(line):
        prefix = braced_m.group(1)
        items = (item.strip().split(" as ")[0].strip() for item in braced_m.group(2).split(","))
        return [
            ImportEdge(source_module=rel_path, raw_import=f"{prefix}::{clean}", line=idx)
            for clean in items
            if clean and clean != "self"
        ]
    if use_m := RUST_USE_RE.match(line):
        return [ImportEdge(source_module=rel_path, raw_import=use_m.group(1), line=idx)]
    return None


def _parse_rust_type_line(line: str, idx: int, classes: dict[str, ParsedClass]) -> None:
    """Parse Rust `trait`, `struct`/`enum`, and `impl Trait for Struct` declarations."""
    if trait_m := RUST_TRAIT_RE.match(line):
        name = trait_m.group(1)
        classes[name] = ParsedClass(name=name, line_start=idx, line_end=idx, is_abstract=True, is_interface=True)
        return
    if struct_m := RUST_STRUCT_RE.match(line):
        classes.setdefault(struct_m.group(1), ParsedClass(name=struct_m.group(1), line_start=idx, line_end=idx))
        return
    if impl_m := RUST_IMPL_FOR_RE.match(line):
        trait_name = impl_m.group(1).split("::")[-1]
        struct_name = impl_m.group(2)
        target = classes.setdefault(struct_name, ParsedClass(name=struct_name, line_start=idx, line_end=idx))
        if trait_name not in target.bases:
            target.bases.append(trait_name)


def _extract_rust_structures(
    lines: list[str],
    rel_path: str,
) -> tuple[list[ImportEdge], list[ParsedClass]]:
    """Extract Rust `crate::`/`mod` imports, `trait`s, `struct`s, and `impl Trait for Struct`."""
    imports: list[ImportEdge] = []
    classes: dict[str, ParsedClass] = {}
    for idx, line in enumerate(lines, start=1):
        parsed_edges = _parse_rust_import_line(line, idx, rel_path)
        if parsed_edges is not None:
            imports.extend(parsed_edges)
        else:
            _parse_rust_type_line(line, idx, classes)
    return imports, list(classes.values())


def _parse_go_type_line(line: str, idx: int) -> ParsedClass | None:
    """Parse Go `type Name interface|struct` declaration on a single line."""
    if iface_m := GO_INTERFACE_RE.match(line):
        return ParsedClass(name=iface_m.group(1), line_start=idx, line_end=idx, is_abstract=True, is_interface=True)
    if struct_m := GO_STRUCT_RE.match(line):
        return ParsedClass(name=struct_m.group(1), line_start=idx, line_end=idx)
    return None


def _extract_go_structures(
    lines: list[str],
    rel_path: str,
) -> tuple[list[ImportEdge], list[ParsedClass]]:
    """Extract Go imports, interfaces, and structs."""
    imports: list[ImportEdge] = []
    classes: list[ParsedClass] = []
    in_import_block = False

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("import ("):
            in_import_block = True
            continue
        if in_import_block and stripped == ")":
            in_import_block = False
            continue
        if in_import_block or stripped.startswith("import "):
            if imp_m := GO_IMPORT_STR_RE.match(line):
                imports.append(ImportEdge(source_module=rel_path, raw_import=imp_m.group(1), line=idx))
            continue
        if parsed_cls := _parse_go_type_line(line, idx):
            classes.append(parsed_cls)

    return imports, classes


def _parse_generic_params(raw_arg_list: str) -> int:
    """Count non-receiver parameters in a generic function signature."""
    count = 0
    for item in raw_arg_list.split(","):
        cleaned = item.strip()
        if cleaned and cleaned not in ("self", "&self", "&mut self"):
            count += 1
    return count


def _count_window_branches_and_asserts(window: list[str]) -> tuple[int, int]:
    """Count approximate cyclomatic branches and test assertions inside `window`."""
    branches = 1
    assertions = 0
    for ln in window:
        branches += len(BRANCH_RE.findall(ln))
        if "assert" in ln or "t.Error" in ln or "t.Fatal" in ln:
            assertions += 1
    return branches, assertions


def _build_generic_function(
    idx: int,
    match: re.Match[str],
    lines: list[str],
    language: str,
) -> ParsedFunction:
    """Build a heuristic `ParsedFunction` from a matched signature line."""
    name = match.group(1)
    window = lines[idx : min(len(lines), idx + 40)]
    cyc, assertions = _count_window_branches_and_asserts(window)
    has_rust_attr = idx > 0 and "#[test]" in lines[idx - 1]
    is_test = name.lower().startswith("test") or (language == "rust" and has_rust_attr)
    return ParsedFunction(
        name=name,
        qualname=name,
        line_start=idx + 1,
        line_end=idx + len(window),
        sloc=len(window),
        cyclomatic=cyc,
        param_count=_parse_generic_params(match.group(2)),
        is_test=is_test,
        assertion_count=assertions,
    )


def _finish_gherkin_scenario(name: str, start: int, end: int, then_count: int) -> ParsedFunction:
    """Create a `ParsedFunction` representing one Gherkin scenario block."""
    return ParsedFunction(
        name=name,
        qualname=name,
        line_start=start,
        line_end=max(start, end),
        sloc=max(1, end - start + 1),
        cyclomatic=1,
        is_test=True,
        assertion_count=then_count,
    )


def _extract_gherkin_scenarios(lines: list[str]) -> list[ParsedFunction]:
    """Extract Gherkin scenarios and count `Then`/`Entonces` verification steps."""
    scenarios: list[ParsedFunction] = []
    cur_name: str | None = None
    cur_start = 1
    then_count = 0

    for idx, line in enumerate(lines, start=1):
        match = GHERKIN_SCENARIO_RE.match(line)
        if match:
            if cur_name is not None:
                scenarios.append(_finish_gherkin_scenario(cur_name, cur_start, idx - 1, then_count))
            cur_name = match.group(1).strip()
            cur_start = idx
            then_count = 0
        elif cur_name is not None and GHERKIN_THEN_RE.match(line):
            then_count += 1

    if cur_name is not None:
        scenarios.append(_finish_gherkin_scenario(cur_name, cur_start, len(lines), then_count))
    return scenarios


def _extract_functions(lines: list[str], language: str) -> list[ParsedFunction]:
    """Extract approximate function metrics across generic languages."""
    if language == "gherkin":
        return _extract_gherkin_scenarios(lines)
    functions: list[ParsedFunction] = []
    for idx, line in enumerate(lines):
        if match := FUNC_SIG_RE.match(line):
            functions.append(_build_generic_function(idx, match, lines, language))
    return functions


class GenericParser(LanguageParser):
    """Heuristic parser with Rust and Go dependency/interface extraction."""

    def parse(self, scanned: ScannedFile) -> ParsedModule:
        """Compute SLOC, comment density, functions, and Rust/Go architectural structures."""
        comment_prefixes = ("#",) if scanned.language == "ruby" else ("//", "#")
        sloc, comment_lines, normalized = compute_generic_normalized_lines(scanned.lines, comment_prefixes)
        tokens = TOKEN_RE.findall(scanned.content)
        halstead = len(tokens) * math.log2(max(2, len(set(tokens)))) if tokens else 0.0

        imports: list[ImportEdge] = []
        classes: list[ParsedClass] = []
        if scanned.language == "rust":
            imports, classes = _extract_rust_structures(scanned.lines, scanned.rel_path)
        elif scanned.language == "go":
            imports, classes = _extract_go_structures(scanned.lines, scanned.rel_path)

        return ParsedModule(
            file=scanned,
            rel_path=scanned.rel_path,
            language=scanned.language,
            category=scanned.category,
            loc=len(scanned.lines),
            sloc=sloc,
            comment_lines=comment_lines,
            halstead_volume=halstead,
            functions=_extract_functions(scanned.lines, scanned.language),
            classes=classes,
            imports=imports,
            normalized_lines=normalized,
        )
