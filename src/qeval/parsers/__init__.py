"""Parser registry, import graph resolution, and `ProjectContext` builder."""

from __future__ import annotations

from pathlib import Path

from qeval.config import QEvalConfig
from qeval.parsers.base import LanguageParser, ParsedModule, ProjectContext
from qeval.parsers.generic_parser import GenericParser
from qeval.parsers.jsts_parser import JsTsParser
from qeval.parsers.python_parser import PythonParser
from qeval.scanner import ScanResult

_PYTHON_PARSER = PythonParser()
_JSTS_PARSER = JsTsParser()
_GENERIC_PARSER = GenericParser()

_PARSERS_BY_LANG: dict[str, LanguageParser] = {
    "python": _PYTHON_PARSER,
    "typescript": _JSTS_PARSER,
    "javascript": _JSTS_PARSER,
}

_JSTS_CANDIDATE_SUFFIXES: tuple[str, ...] = (
    "",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    "/index.ts",
    "/index.tsx",
    "/index.js",
    "/index.jsx",
)


def get_parser(language: str) -> LanguageParser:
    """Return the appropriate parser instance for a detected language."""
    return _PARSERS_BY_LANG.get(language, _GENERIC_PARSER)


def _build_python_module_index(modules: list[ParsedModule]) -> dict[str, str]:
    """Map dotted Python module paths (including `src/`-stripped aliases) to relative paths."""
    index: dict[str, str] = {}
    for mod in modules:
        if mod.language != "python":
            continue
        rel = mod.rel_path
        stem = rel[:-3] if rel.endswith(".py") else rel
        if stem.endswith("/__init__"):
            stem = stem[: -len("/__init__")]
        dotted = stem.replace("/", ".")
        if dotted:
            index[dotted] = rel
        for prefix in ("src.", "app.", "lib."):
            if dotted.startswith(prefix):
                index[dotted[len(prefix) :]] = rel
    return index


def _resolve_python_import(
    source_rel: str,
    raw_import: str,
    py_index: dict[str, str],
) -> str | None:
    """Resolve an absolute or relative Python import to an internal `rel_path`."""
    if raw_import.startswith("."):
        dots = len(raw_import) - len(raw_import.lstrip("."))
        remainder = raw_import.lstrip(".")
        pkg_parts = Path(source_rel).parent.parts
        up = dots - 1
        if up > len(pkg_parts):
            return None
        base_parts = pkg_parts[: len(pkg_parts) - up] if up > 0 else pkg_parts
        target_parts = list(base_parts) + ([p for p in remainder.split(".") if p] if remainder else [])
    else:
        target_parts = raw_import.split(".")

    for size in range(len(target_parts), 0, -1):
        prefix = ".".join(target_parts[:size])
        if prefix in py_index:
            return py_index[prefix]
    return None


def _resolve_jsts_import(
    source_rel: str,
    raw_import: str,
    all_paths: set[str],
) -> str | None:
    """Resolve relative JS/TS imports against project source paths."""
    if not raw_import.startswith("."):
        return None
    source_dir = Path(source_rel).parent
    joined = (source_dir / raw_import).as_posix()
    normalized = Path(joined).as_posix()
    # Collapse `..` segments safely using posixpath normpath semantics.
    import posixpath

    norm_base = posixpath.normpath(normalized)
    for suffix in _JSTS_CANDIDATE_SUFFIXES:
        candidate = f"{norm_base}{suffix}"
        if candidate in all_paths:
            return candidate
    return None


def _rust_crate_root(source_rel: str) -> str:
    """Return the crate source root directory prefix (`src` or nearest `.../src`) for a Rust file."""
    parts = Path(source_rel).parts
    for idx in range(len(parts) - 1, -1, -1):
        if parts[idx] == "src":
            return "/".join(parts[: idx + 1])
    return ""


def _resolve_rust_import(source_rel: str, raw_import: str, all_paths: set[str]) -> str | None:
    """Resolve Rust `mod::name` or `crate::...` imports against known project paths."""
    if raw_import.startswith("mod::"):
        mod_name = raw_import[5:]
        src_dir = Path(source_rel).parent.as_posix()
        stem = Path(source_rel).stem
        prefix = "" if src_dir == "." else f"{src_dir}/"
        for cand in (f"{prefix}{mod_name}.rs", f"{prefix}{mod_name}/mod.rs", f"{prefix}{stem}/{mod_name}.rs"):
            if cand in all_paths:
                return cand
        return None

    if not raw_import.startswith("crate::"):
        return None
    parts = raw_import[len("crate::") :].split("::")
    crate_root = _rust_crate_root(source_rel)
    base_prefix = f"{crate_root}/" if crate_root else ""
    for size in range(len(parts), 0, -1):
        sub = "/".join(parts[:size])
        for cand in (f"{base_prefix}{sub}.rs", f"{base_prefix}{sub}/mod.rs"):
            if cand in all_paths:
                return cand
    return None


def _resolve_go_import(raw_import: str, all_paths: set[str]) -> str | None:
    """Resolve internal Go package imports by matching directory suffixes."""
    clean = raw_import.strip("/")
    for path in sorted(all_paths):
        if path.endswith(".go") and (path.startswith(clean + "/") or f"/{clean}/" in path):
            return path
    return None


def _resolve_single_edge(
    mod: ParsedModule,
    raw_import: str,
    py_index: dict[str, str],
    all_paths: set[str],
) -> str | None:
    """Resolve one import string according to module language."""
    if mod.language == "python":
        return _resolve_python_import(mod.rel_path, raw_import, py_index)
    if mod.language in ("typescript", "javascript"):
        return _resolve_jsts_import(mod.rel_path, raw_import, all_paths)
    if mod.language == "rust":
        return _resolve_rust_import(mod.rel_path, raw_import, all_paths)
    if mod.language == "go":
        return _resolve_go_import(raw_import, all_paths)
    return None


def resolve_internal_imports(modules: list[ParsedModule]) -> None:
    """Populate `target_module` on internal `ImportEdge` entries across all parsed modules."""
    py_index = _build_python_module_index(modules)
    all_paths = {mod.rel_path for mod in modules}

    for mod in modules:
        for edge in mod.imports:
            target = _resolve_single_edge(mod, edge.raw_import, py_index, all_paths)
            if target and target != mod.rel_path:
                edge.target_module = target


def build_project_context(scan_result: ScanResult, config: QEvalConfig) -> ProjectContext:
    """Parse all scanned files and construct a unified `ProjectContext`."""
    source_modules = [get_parser(item.language).parse(item) for item in scan_result.source_files]
    test_modules = [get_parser(item.language).parse(item) for item in scan_result.test_files]
    resolve_internal_imports(source_modules)

    all_by_path: dict[str, ParsedModule] = {}
    for mod in source_modules + test_modules:
        all_by_path[mod.rel_path] = mod

    return ProjectContext(
        root_path=scan_result.root_path,
        config=config,
        scan_result=scan_result,
        source_modules=source_modules,
        test_modules=test_modules,
        config_files=scan_result.config_files,
        all_modules_by_path=all_by_path,
    )
