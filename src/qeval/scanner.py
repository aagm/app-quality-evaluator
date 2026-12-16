"""Repository file discovery, classification, and suppression directive extraction."""

from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import os
from pathlib import Path
import re

DEFAULT_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        "target",
        ".next",
        "coverage",
        "htmlcov",
    }
)

LANGUAGE_EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".pyw": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".php": "php",
    ".feature": "gherkin",
}

CONFIG_FILENAMES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "uv.lock",
        "package.json",
        "package-lock.json",
        "cargo.lock",
        "tsconfig.json",
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        ".env",
        ".env.local",
        ".env.production",
        "credentials.json",
    }
)

SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "*.pem",
    "*.key",
    "*.p12",
    "id_rsa",
    "credentials.json",
)

SENSITIVE_SAFE_EXCEPTIONS: tuple[str, ...] = (
    ".env.example",
    ".env.sample",
    ".env.template",
)

TEST_DIRS: frozenset[str] = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "spec",
        "specs",
        "e2e",
        "cypress",
        "playwright",
        "features",
        "bdd",
        "uat",
        "acceptance",
    }
)

IGNORE_DIRECTIVE_RE = re.compile(
    r"(?:#|//)\s*qeval:ignore\s+([A-Za-z0-9_,\-\s]+?)(?:\s+--.*)?$"
)


@dataclass
class ScannedFile:
    """Represents a classified source, test, or configuration file."""

    path: Path
    rel_path: str
    category: str
    language: str
    content: str
    lines: list[str]
    ignored_rules: dict[int, set[str]] = field(default_factory=dict)


@dataclass
class ScanResult:
    """Output of scanning a project tree."""

    root_path: Path
    source_files: list[ScannedFile] = field(default_factory=list)
    test_files: list[ScannedFile] = field(default_factory=list)
    config_files: list[ScannedFile] = field(default_factory=list)
    sensitive_unignored_files: list[str] = field(default_factory=list)
    detected_languages: list[str] = field(default_factory=list)
    gitignore_patterns: list[str] = field(default_factory=list)
    generated_files: list[str] = field(default_factory=list)  # code/test files skipped as generated


GENERATED_HEADER_LINES = 15
_COMMENT_PREFIXES: tuple[str, ...] = ("//", "#", "/*", "*", "<!--", "--", ";")
_GENERATED_MARKER_RE = re.compile(
    r"@generated\b|\bdo not (?:edit|modify)\b|\bauto-?generated\b|\bautomatically generated\b",
    re.IGNORECASE,
)


def is_generated_content(lines: list[str]) -> bool:
    """Return True if a header comment says the file is generated (`@generated`, `DO NOT EDIT`...).

    Only comment lines among the first `GENERATED_HEADER_LINES` count, the way GitHub Linguist,
    Go (`// Code generated ... DO NOT EDIT.`) and Payload/protoc/OpenAPI generators mark their output.
    """
    for raw in lines[:GENERATED_HEADER_LINES]:
        line = raw.strip()
        if line.startswith(_COMMENT_PREFIXES) and _GENERATED_MARKER_RE.search(line):
            return True
    return False


def read_ignore_file(path: Path) -> list[str]:
    """Public alias of `_read_ignore_file` for gitignore-style pattern files."""
    return _read_ignore_file(path)


def _read_ignore_file(path: Path) -> list[str]:
    """Read non-empty, non-comment patterns from a gitignore-style file."""
    if not path.exists():
        return []
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _match_unqualified_pattern(rel_path: str, pattern: str, is_dir: bool) -> bool:
    """Match a pattern without `/` against filename or parent directory segments."""
    name = rel_path.split("/")[-1]
    if fnmatch.fnmatch(name, pattern):
        return True
    if is_dir and fnmatch.fnmatch(rel_path, pattern):
        return True
    return any(fnmatch.fnmatch(part, pattern) for part in rel_path.split("/")[:-1])


def _match_pattern(rel_path: str, pattern: str, is_dir: bool) -> bool:
    """Evaluate a gitignore/glob pattern against a POSIX relative path."""
    clean = pattern.lstrip("/")
    dir_only = clean.endswith("/")
    clean = clean.rstrip("/")
    if dir_only and not is_dir and not rel_path.startswith(clean + "/"):
        return any(fnmatch.fnmatch(part, clean) for part in rel_path.split("/")[:-1])
    if "/" not in clean:
        return _match_unqualified_pattern(rel_path, clean, is_dir)

    normalized = clean.replace("**/", "*")
    return (
        fnmatch.fnmatch(rel_path, clean)
        or fnmatch.fnmatch(rel_path, normalized)
        or rel_path.startswith(clean + "/")
    )


def _is_ignored_by_patterns(rel_path: str, patterns: list[str], is_dir: bool) -> bool:
    """Return True if path matches any ignore pattern taking `!` negations into account."""
    ignored = False
    for pattern in patterns:
        if pattern.startswith("!"):
            if _match_pattern(rel_path, pattern[1:], is_dir=is_dir):
                ignored = False
        elif _match_pattern(rel_path, pattern, is_dir=is_dir):
            ignored = True
    return ignored


def _is_sensitive_filename(rel_path: str) -> bool:
    """Check whether a relative path looks like a sensitive credential file."""
    name = Path(rel_path).name.lower()
    if name in SENSITIVE_SAFE_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_FILE_PATTERNS)


def _is_test_filename(name: str) -> bool:
    """Return True if filename follows common unit test naming conventions."""
    if name.startswith("test_") or name.endswith(("_test.py", "_test.go")):
        return True
    return ".test." in name or ".spec." in name


def _classify_file(rel_path: str, language: str) -> str | None:
    """Classify a file into `source`, `test`, `config`, or `None` if unsupported."""
    lower_rel = rel_path.lower()
    name = Path(lower_rel).name
    if name in CONFIG_FILENAMES or name.startswith(".env"):
        return "config"
    if name.endswith((".pem", ".key")) and not name.endswith(".pub"):
        return "config"
    if language == "gherkin":
        return "test"
    if language == "other":
        return None
    in_test_dir = any(part in TEST_DIRS for part in lower_rel.split("/")[:-1])
    return "test" if (in_test_dir or _is_test_filename(name)) else "source"


def extract_inline_ignores(lines: list[str]) -> dict[int, set[str]]:
    """Parse `# qeval:ignore` / `// qeval:ignore` directives per line number (1-based)."""
    ignored: dict[int, set[str]] = {}
    for idx, line in enumerate(lines, start=1):
        match = IGNORE_DIRECTIVE_RE.search(line)
        if not match:
            continue
        rules = {
            token.strip().upper()
            for token in re.split(r"[,\s]+", match.group(1))
            if token.strip()
        }
        if not rules:
            continue
        ignored.setdefault(idx, set()).update(rules)
        if not line[: match.start()].strip():
            ignored.setdefault(idx + 1, set()).update(rules)
    return ignored


def _build_scanned_file(
    file_path: Path,
    rel_path: str,
    lang_filter: set[str] | None,
) -> ScannedFile | None:
    """Read and classify a single candidate file if eligible."""
    language = LANGUAGE_EXTENSIONS.get(file_path.suffix.lower(), "other")
    category = _classify_file(rel_path, language)
    if category is None:
        return None
    if category != "config" and lang_filter is not None and language not in lang_filter:
        return None
    try:
        if file_path.stat().st_size > 2_000_000:
            return None
        content = file_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None

    lines = content.splitlines()
    return ScannedFile(
        path=file_path,
        rel_path=rel_path,
        category=category,
        language=language,
        content=content,
        lines=lines,
        ignored_rules=extract_inline_ignores(lines),
    )


def _prune_subdirs(rel_dir: str, dirnames: list[str], all_ignores: list[str]) -> list[str]:
    """Filter out ignored directories during `os.walk` traversal."""
    kept: list[str] = []
    for dirname in sorted(dirnames):
        if dirname in DEFAULT_IGNORED_DIRS:
            continue
        sub_rel = f"{rel_dir}/{dirname}" if rel_dir else dirname
        if not _is_ignored_by_patterns(sub_rel, all_ignores, is_dir=True):
            kept.append(dirname)
    return kept


def _register_scanned_file(
    scanned: ScannedFile,
    result: ScanResult,
    language_counts: dict[str, int],
) -> None:
    """Append a classified `ScannedFile` to its corresponding bucket in `ScanResult`."""
    if scanned.category == "source":
        result.source_files.append(scanned)
        language_counts[scanned.language] = language_counts.get(scanned.language, 0) + 1
    elif scanned.category == "test":
        result.test_files.append(scanned)
    else:
        result.config_files.append(scanned)


def _process_walk_file(
    resolved_root: Path,
    dirpath: str,
    filename: str,
    ignore_sets: tuple[list[str], list[str]],
    lang_filter: set[str] | None,
    result: ScanResult,
    language_counts: dict[str, int],
    skip_generated: bool = True,
) -> None:
    """Inspect and register a single discovered file entry (generated code is set aside)."""
    all_ignores, gitignore_patterns = ignore_sets
    file_path = Path(dirpath) / filename
    rel_path = file_path.relative_to(resolved_root).as_posix()
    if _is_sensitive_filename(rel_path) and not _is_ignored_by_patterns(rel_path, gitignore_patterns, is_dir=False):
        result.sensitive_unignored_files.append(rel_path)
    if _is_ignored_by_patterns(rel_path, all_ignores, is_dir=False):
        return
    scanned = _build_scanned_file(file_path, rel_path, lang_filter)
    if scanned is None:
        return
    if skip_generated and scanned.category != "config" and is_generated_content(scanned.lines):
        result.generated_files.append(rel_path)
        return
    _register_scanned_file(scanned, result, language_counts)


def scan_project(
    root_path: Path,
    exclude_patterns: list[str] | None = None,
    allowed_languages: list[str] | None = None,
    qevalignore_patterns: list[str] | None = None,
    skip_generated: bool = True,
) -> ScanResult:
    """Walk `root_path`, honoring ignore rules, and classify project files.

    `qevalignore_patterns` replaces the patterns read from `root_path/.qevalignore`
    (used by `qeval check` so that a change cannot exclude its own files).
    """
    resolved_root = root_path.resolve()
    gitignore_patterns = _read_ignore_file(resolved_root / ".gitignore")
    if qevalignore_patterns is None:
        qevalignore_patterns = _read_ignore_file(resolved_root / ".qevalignore")
    all_ignores = gitignore_patterns + qevalignore_patterns + list(exclude_patterns or [])
    lang_filter = (
        {lang.lower() for lang in allowed_languages}
        if allowed_languages and "auto" not in allowed_languages
        else None
    )

    result = ScanResult(root_path=resolved_root, gitignore_patterns=gitignore_patterns)
    language_counts: dict[str, int] = {}

    for dirpath, dirnames, filenames in os.walk(resolved_root):
        rel_dir = Path(dirpath).relative_to(resolved_root).as_posix()
        dirnames[:] = _prune_subdirs("" if rel_dir == "." else rel_dir, dirnames, all_ignores)
        for filename in sorted(filenames):
            _process_walk_file(
                resolved_root,
                dirpath,
                filename,
                (all_ignores, gitignore_patterns),
                lang_filter,
                result,
                language_counts,
                skip_generated,
            )

    result.detected_languages = [
        lang for lang, _ in sorted(language_counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return result
