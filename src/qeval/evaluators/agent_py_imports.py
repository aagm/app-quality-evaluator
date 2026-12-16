"""`AGENT-002` for Python: imports of packages, modules or symbols that do not exist.

Resolution follows Python and pytest semantics: project modules are looked up from
`sys.path`-like roots derived from the `__init__.py` layout, third-party packages from
every manifest (pyproject, requirements, uv.lock, Pipfile) and project virtualenvs. When
there is no evidence (no manifest, optional or `TYPE_CHECKING` imports, dynamic exports)
the import is accepted.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tomllib

from qeval.evaluators.agent_common import agent_finding, nested_statements
from qeval.models import Finding, Severity
from qeval.parsers.base import ParsedModule, ProjectContext
from qeval.scanner import DEFAULT_IGNORED_DIRS

_NORM_RE = re.compile(r"[-_.]+")
_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_EGG_RE = re.compile(r"#egg=([A-Za-z0-9._-]+)")
NEWER_STDLIB: frozenset[str] = frozenset({"annotationlib", "compression", "_interpreters", "_interpqueues"})
PYTHON_STDLIB: frozenset[str] = frozenset(sys.stdlib_module_names) | {"__future__"} | NEWER_STDLIB
ALWAYS_AVAILABLE: frozenset[str] = frozenset({"pip", "setuptools", "pkg_resources", "_typeshed", "typing_extensions"})
IMPORT_ALIASES: dict[str, tuple[str, ...]] = {
    "yaml": ("pyyaml",), "PIL": ("pillow",), "sklearn": ("scikit-learn",), "skimage": ("scikit-image",),
    "cv2": ("opencv-python", "opencv-python-headless", "opencv-contrib-python"),
    "bs4": ("beautifulsoup4",), "dateutil": ("python-dateutil",), "jwt": ("pyjwt",), "dotenv": ("python-dotenv",),
    "attr": ("attrs",), "Crypto": ("pycryptodome", "pycryptodomex"), "OpenSSL": ("pyopenssl",),
    "magic": ("python-magic",), "docx": ("python-docx",), "pptx": ("python-pptx",), "serial": ("pyserial",),
    "zmq": ("pyzmq",), "git": ("gitpython",), "fitz": ("pymupdf",), "MySQLdb": ("mysqlclient",),
    "psycopg2": ("psycopg2-binary",), "multipart": ("python-multipart",), "jose": ("python-jose",),
    "slugify": ("python-slugify",), "telegram": ("python-telegram-bot",), "socketio": ("python-socketio",),
    "_pytest": ("pytest",), "win32api": ("pywin32",), "faiss": ("faiss-cpu", "faiss-gpu"), "github": ("pygithub",),
}
VENV_DIRS: tuple[str, ...] = (".venv", "venv", "env")
IMPORT_GUARD_EXCEPTIONS: frozenset[str] = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})
MANIFEST_MAX_DEPTH = 4


def normalize_dist_name(name: str) -> str:
    """Normalize a distribution name following PEP 503 (`Foo_Bar.baz` -> `foo-bar-baz`)."""
    return _NORM_RE.sub("-", name).lower().strip("-")


# --- Third-party evidence ------------------------------------------------------------------


@dataclass
class PythonDependencyEvidence:
    """Declared distributions and installed import names available to the project."""

    declared: set[str] = field(default_factory=set)
    installed: set[str] = field(default_factory=set)

    @property
    def available(self) -> bool:
        """Return True when there is any evidence to judge third-party imports."""
        return bool(self.declared or self.installed)

    def provides(self, top_level: str) -> bool:
        """Return True if `top_level` is importable according to manifests or the virtualenv."""
        if top_level in self.installed or top_level in ALWAYS_AVAILABLE:
            return True
        norm = normalize_dist_name(top_level)
        candidates = {norm, *(normalize_dist_name(a) for a in IMPORT_ALIASES.get(top_level, ()))}
        if candidates & self.declared:
            return True
        joined = norm.replace("-", "")  # `pythonjsonlogger` is provided by `python-json-logger`
        return any(_dist_matches(dist, norm) or dist.replace("-", "") == joined for dist in self.declared)


def _dist_matches(dist: str, norm: str) -> bool:
    """Match common distribution naming patterns (`google-genai` provides `google`)."""
    return dist.startswith(norm + "-") or dist.endswith("-" + norm) or dist in (f"py{norm}", f"{norm}py")


def _requirement_name(line: str) -> str | None:
    """Extract the distribution name from one requirement specifier line."""
    stripped = line.strip()
    egg = _EGG_RE.search(stripped)
    if egg:
        return egg.group(1)
    if not stripped or stripped.startswith(("#", "-", "git+", "http://", "https://", "file:", ".", "/")):
        return None
    match = _REQ_NAME_RE.match(stripped)
    return match.group(1) if match else None


def _strings_in(value: object) -> list[str]:
    """Flatten requirement lists and tables into strings (table keys count as names)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [str(k) for k in value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _table(data: object, *keys: str) -> object:
    """Safely walk nested TOML tables."""
    for key in keys:
        if not isinstance(data, dict):
            return {}
        data = data.get(key, {})
    return data


def _pyproject_requirements(data: dict[str, object]) -> list[str]:
    """Collect requirement strings and names from PEP 621, dependency groups, Poetry and PDM tables."""
    groups: list[object] = [
        _table(data, "project", "dependencies"),
        _table(data, "tool", "poetry", "dependencies"),
        _table(data, "tool", "poetry", "dev-dependencies"),
    ]
    for nested in (
        _table(data, "project", "optional-dependencies"),
        _table(data, "dependency-groups"),
        _table(data, "tool", "pdm", "dev-dependencies"),
    ):
        groups.extend(nested.values() if isinstance(nested, dict) else [])
    poetry_groups = _table(data, "tool", "poetry", "group")
    if isinstance(poetry_groups, dict):
        groups.extend(_table(g, "dependencies") for g in poetry_groups.values())
    names = [s for group in groups for s in _strings_in(group)]
    project_name = _table(data, "project", "name")
    return names + ([project_name] if isinstance(project_name, str) else [])


def _read_toml(path: Path) -> dict[str, object]:
    """Read a TOML file, returning an empty mapping on any error."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _iter_manifest_files(root: Path) -> list[Path]:
    """Find Python manifests anywhere in the repository (bounded depth, ignored dirs pruned)."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [] if depth >= MANIFEST_MAX_DEPTH else [d for d in dirnames if d not in DEFAULT_IGNORED_DIRS]
        for name in filenames:
            if name in ("pyproject.toml", "uv.lock", "Pipfile", "setup.cfg") or (name.startswith("requirements") and name.endswith(".txt")):
                found.append(Path(dirpath) / name)
    return found


def _pyproject_names(path: Path) -> list[str]:
    """Distribution names declared in a pyproject.toml."""
    return [n for r in _pyproject_requirements(_read_toml(path)) if (n := _requirement_name(r))]


def _uv_lock_names(path: Path) -> list[str]:
    """Resolved package names in a uv.lock."""
    packages = _read_toml(path).get("package", [])
    return [str(p["name"]) for p in packages if isinstance(p, dict) and p.get("name")] if isinstance(packages, list) else []


def _pipfile_names(path: Path) -> list[str]:
    """Package names in a Pipfile."""
    data = _read_toml(path)
    return [*_strings_in(data.get("packages", {})), *_strings_in(data.get("dev-packages", {}))]


def _requirements_names(path: Path) -> list[str]:
    """Distribution names in a requirements-style file."""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    return [n for line in lines if (n := _requirement_name(line))]


_MANIFEST_READERS = {"pyproject.toml": _pyproject_names, "uv.lock": _uv_lock_names, "Pipfile": _pipfile_names}


def _manifest_names(path: Path) -> list[str]:
    """Return distribution names declared in one manifest file."""
    return _MANIFEST_READERS.get(path.name, _requirements_names)(path)


def _site_packages_dirs(root: Path) -> list[Path]:
    """Locate site-packages directories of project-local virtualenvs."""
    found: list[Path] = []
    for venv in VENV_DIRS:
        base = root / venv
        if base.is_dir():
            found.extend(p for p in base.glob("lib/python*/site-packages") if p.is_dir())
            found.extend(p for p in [base / "Lib" / "site-packages"] if p.is_dir())
    return found


def _register_site_entry(entry: Path, evidence: PythonDependencyEvidence) -> None:
    """Register one site-packages entry as an installed distribution or importable name."""
    name = entry.name
    if name.endswith((".dist-info", ".egg-info")):
        evidence.declared.add(normalize_dist_name(name.split("-")[0]))
        top_level = entry / "top_level.txt"
        if top_level.is_file():
            evidence.installed.update(t.strip() for t in top_level.read_text(errors="ignore").splitlines() if t.strip())
    elif entry.is_dir() and name != "__pycache__":
        evidence.installed.add(name)
    elif name.endswith((".py", ".so", ".pyd")):
        evidence.installed.add(name.split(".")[0])


def collect_python_evidence(root: Path) -> PythonDependencyEvidence:
    """Build dependency evidence from every manifest and project virtualenv."""
    evidence = PythonDependencyEvidence()
    for manifest in _iter_manifest_files(root):
        evidence.declared.update(normalize_dist_name(n) for n in _manifest_names(manifest))
    for site in _site_packages_dirs(root):
        try:
            for entry in site.iterdir():
                _register_site_entry(entry, evidence)
        except OSError:
            continue
    return evidence


# --- Local module resolution ----------------------------------------------------------------


def _parent(rel_dir: str) -> str:
    """Return the parent of a POSIX relative directory (`""` is the repository root)."""
    parent = str(PurePosixPath(rel_dir).parent)
    return "" if parent == "." else parent


class LocalPythonIndex:
    """Resolve dotted imports the way Python and pytest do, from `sys.path`-like roots."""

    def __init__(self, modules: list[ParsedModule]) -> None:
        py_modules = [m for m in modules if m.language == "python"]
        self.by_path: dict[str, ParsedModule] = {m.rel_path: m for m in py_modules}
        self.dirs: set[str] = set()
        for rel in self.by_path:
            current = str(PurePosixPath(rel).parent)
            while current not in ("", "."):
                self.dirs.add(current)
                current = str(PurePosixPath(current).parent)
        self.roots: set[str] = {"", "src"} | {self._root_of(rel) for rel in self.by_path}
        # src layout: a `src` folder is what packaging tools put on sys.path, even if it has an `__init__.py`
        self.roots |= {d for d in self.dirs if PurePosixPath(d).name == "src"}

    def _is_package(self, rel_dir: str) -> bool:
        """Return True if `rel_dir` contains an `__init__.py`."""
        return f"{rel_dir}/__init__.py" in self.by_path

    def _root_of(self, rel_path: str) -> str:
        """Return the directory Python would put on `sys.path` to import `rel_path`."""
        current = str(PurePosixPath(rel_path).parent)
        current = "" if current == "." else current
        while current and self._is_package(current):
            current = _parent(current)
        return current

    def _candidates(self, dotted: str) -> list[str]:
        """Return relative base paths `root/a/b` for a dotted name `a.b` from every root."""
        tail = dotted.replace(".", "/")
        return [f"{root}/{tail}" if root else tail for root in self.roots]

    def resolves(self, dotted: str) -> bool:
        """Return True if `dotted` is a module, package or namespace directory of the project."""
        return any(
            f"{base}.py" in self.by_path or f"{base}/__init__.py" in self.by_path or base in self.dirs
            for base in self._candidates(dotted)
        )

    def is_concrete(self, dotted: str) -> bool:
        """Return True if `dotted` is a real module or `__init__` package (not just a folder name)."""
        return any(f"{base}.py" in self.by_path or f"{base}/__init__.py" in self.by_path for base in self._candidates(dotted))

    def modules_for(self, dotted: str) -> list[ParsedModule] | None:
        """Return parsed modules for `dotted`, or None if it is a namespace (exports unknown)."""
        found: list[ParsedModule] = []
        for base in self._candidates(dotted):
            for rel in (f"{base}.py", f"{base}/__init__.py"):
                if rel in self.by_path:
                    found.append(self.by_path[rel])
        return found or None


def module_exports(tree: ast.Module) -> set[str] | None:
    """Return top-level names a module defines, or None when it exports dynamically."""
    names: set[str] = set()
    stack: list[ast.stmt] = list(tree.body)
    while stack:
        node = stack.pop()
        bound = _statement_bindings(node)
        if bound is None:
            return None
        names.update(bound)
        stack.extend(nested_statements(node))
    return names


def _statement_bindings(node: ast.stmt) -> list[str] | None:
    """Names bound by one top-level statement; None if the module exports dynamically."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return None if node.name == "__getattr__" else [node.name]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _import_bindings(node)
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)]
    return _type_alias_bindings(node)


def _type_alias_bindings(node: ast.stmt) -> list[str]:
    """Name bound by a PEP 695 `type X = ...` statement."""
    alias_name = getattr(node, "name", None)
    return [alias_name.id] if type(node).__name__ == "TypeAlias" and isinstance(alias_name, ast.Name) else []


def _import_bindings(node: ast.Import | ast.ImportFrom) -> list[str] | None:
    """Names an import statement binds; None for star imports."""
    if any(alias.name == "*" for alias in node.names):
        return None
    return [(alias.asname or alias.name).split(".")[0] for alias in node.names]


# --- Python import walking ------------------------------------------------------------------


@dataclass
class ImportSite:
    """One import statement with its guard and nesting context."""

    node: ast.Import | ast.ImportFrom
    guarded: bool
    in_function: bool


def is_type_checking_test(test: ast.expr) -> bool:
    """Return True for `if TYPE_CHECKING:` / `if typing.TYPE_CHECKING:` (never executed at runtime)."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _handler_catches_import_error(handlers: list[ast.ExceptHandler]) -> bool:
    """Return True if any `except` clause would swallow an `ImportError`."""
    for handler in handlers:
        if handler.type is None:
            return True
        names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if any(isinstance(n, ast.Name) and n.id in IMPORT_GUARD_EXCEPTIONS for n in names):
            return True
    return False


def _visit_try(node: ast.AST, guarded: bool, in_function: bool) -> list[ImportSite]:
    """Collect imports in a `try` statement; ImportError handlers make body and fallbacks optional."""
    catches = _handler_catches_import_error(node.handlers)  # type: ignore[attr-defined]
    sites = collect_import_sites(node.body, guarded or catches, in_function)  # type: ignore[attr-defined]
    for handler in node.handlers:  # type: ignore[attr-defined]
        sites.extend(collect_import_sites(handler.body, guarded or catches, in_function))
    sites.extend(collect_import_sites(node.orelse + node.finalbody, guarded, in_function))  # type: ignore[attr-defined]
    return sites


def collect_import_sites(stmts: list[ast.stmt], guarded: bool = False, in_function: bool = False) -> list[ImportSite]:
    """Collect every import statement with whether it is optional and whether it is function-local."""
    return [site for node in stmts for site in _sites_for(node, guarded, in_function)]


def _sites_for(node: ast.stmt, guarded: bool, in_function: bool) -> list[ImportSite]:
    """Collect import sites for one statement, tracking guards and function scope."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [ImportSite(node, guarded, in_function)]
    if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
        return _visit_try(node, guarded, in_function)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return collect_import_sites(node.body, guarded, True)
    if isinstance(node, ast.If) and is_type_checking_test(node.test):
        return collect_import_sites(node.body, True, in_function) + collect_import_sites(node.orelse, guarded, in_function)
    body = node.body if isinstance(node, ast.ClassDef) else nested_statements(node)
    return collect_import_sites(body, guarded, in_function)


def _import_tops(node: ast.Import | ast.ImportFrom) -> list[str]:
    """Return top-level package names an absolute import refers to."""
    if isinstance(node, ast.ImportFrom):
        return [node.module.split(".")[0]] if node.module and node.level == 0 else []
    return [alias.name.split(".")[0] for alias in node.names]


class PythonImportChecker:
    """Resolve Python imports against stdlib, project modules and declared dependencies."""

    def __init__(self, context: ProjectContext) -> None:
        self.root = context.root_path
        self.index = LocalPythonIndex(context.source_modules + context.test_modules)
        self.evidence = collect_python_evidence(self.root)

    def check(self, mod: ParsedModule) -> list[Finding]:
        """Return `AGENT-002` findings for one parsed Python module."""
        if not isinstance(mod.ast_tree, ast.Module):
            return []
        sites = collect_import_sites(mod.ast_tree.body)
        optional_tops = {top for site in sites if site.guarded for top in _import_tops(site.node)}
        findings: list[Finding] = []
        for site in sites:
            if site.guarded or set(_import_tops(site.node)) & optional_tops:
                continue
            lenient = mod.category == "test" and site.in_function
            findings.extend(self._check_site(mod, site.node, lenient))
        return findings

    def _check_site(self, mod: ParsedModule, node: ast.Import | ast.ImportFrom, lenient: bool) -> list[Finding]:
        """Dispatch one import statement to the relative or absolute resolver."""
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            return self._check_relative(mod, node)
        if isinstance(node, ast.ImportFrom):
            return self._check_absolute(mod, node.module or "", node.lineno, [a.name for a in node.names], lenient)
        return [f for alias in node.names for f in self._check_absolute(mod, alias.name, node.lineno, [], lenient)]

    def _check_absolute(self, mod: ParsedModule, dotted: str, line: int, names: list[str], lenient: bool) -> list[Finding]:
        """Check an absolute import and, for local modules, the imported symbols."""
        top = dotted.split(".")[0]
        if not top or top in PYTHON_STDLIB:
            return []
        if self.index.resolves(top):
            return self._check_local(mod, dotted, line, names)
        if lenient or not self.evidence.available or self.evidence.provides(top):
            return []
        return [
            agent_finding("AGENT-002", Severity.HIGH, mod, line, (
                f"Import no resoluble: paquete `{top}` no declarado ni instalado",
                f"`{dotted}` no es de la librería estándar, no existe en el proyecto y ningún manifiesto "
                "ni virtualenv lo declara. Puede ser una dependencia olvidada o un paquete inventado.",
                "Si es una dependencia real, decláralo en el manifiesto; si no existe, sustitúyelo por una API real.",
            ))
        ]

    def _check_local(self, mod: ParsedModule, dotted: str, line: int, names: list[str]) -> list[Finding]:
        """Verify that a local module exists and defines the imported names."""
        if not self.index.resolves(dotted):
            top = dotted.split(".")[0]
            if not self.index.is_concrete(top) and self.evidence.provides(top):
                return []
            return [
                agent_finding("AGENT-002", Severity.HIGH, mod, line, (
                    f"Import no resoluble: módulo interno `{dotted}` inexistente",
                    f"El proyecto no contiene ningún módulo o paquete `{dotted}`.",
                    "Corrige la ruta del import o crea el módulo; no importes módulos que no existen.",
                ))
            ]
        return [self._missing_symbol(mod, dotted, name, line) for name in self._missing_names(dotted, names)]

    def _missing_names(self, dotted: str, names: list[str]) -> list[str]:
        """Return imported names that no candidate module defines."""
        candidates = self.index.modules_for(dotted)
        if not candidates or "*" in names:
            return []
        exports: set[str] = set()
        for cand in candidates:
            cand_exports = module_exports(cand.ast_tree) if isinstance(cand.ast_tree, ast.Module) else None
            if cand_exports is None:
                return []
            exports |= cand_exports
        return [n for n in names if n not in exports and not self.index.resolves(f"{dotted}.{n}")]

    @staticmethod
    def _missing_symbol(mod: ParsedModule, dotted: str, name: str, line: int) -> Finding:
        """Build a finding for a symbol that the imported local module does not define."""
        return agent_finding("AGENT-002", Severity.HIGH, mod, line, (
            f"Import no resoluble: `{name}` no existe en `{dotted}`",
            f"El módulo `{dotted}` no define `{name}` (ni función, ni clase, ni variable, ni re-export).",
            "Usa un símbolo que exista en el módulo o impleméntalo antes de importarlo.",
        ))

    def _check_relative(self, mod: ParsedModule, node: ast.ImportFrom) -> list[Finding]:
        """Verify that a relative import points at an existing file, package or symbol."""
        base = PurePosixPath(mod.rel_path).parent
        for _ in range(node.level - 1):
            base = base.parent
        prefix = "." * node.level
        if node.module:
            target = base.joinpath(*node.module.split("."))
            if self._path_is_module(target):
                return []
            return [agent_finding("AGENT-002", Severity.HIGH, mod, node.lineno, (
                f"Import relativo no resoluble: `{prefix}{node.module}`",
                f"No existe `{target}.py` ni el paquete `{target}/`.",
                "Corrige la ruta relativa o crea el módulo antes de importarlo.",
            ))]
        if (self.root / base / "__init__.py").is_file():
            return []
        return [
            agent_finding("AGENT-002", Severity.HIGH, mod, node.lineno, (
                f"Import relativo no resoluble: `{alias.name}`",
                f"`from {prefix} import {alias.name}` no corresponde a ningún módulo de `{base}`.",
                "Corrige el nombre importado o crea el módulo correspondiente.",
            ))
            for alias in node.names
            if alias.name != "*" and not self._path_is_module(base / alias.name)
        ]

    def _path_is_module(self, rel: PurePosixPath) -> bool:
        """Return True if `rel` is a module file or package directory on disk."""
        full = self.root / rel
        return full.with_suffix(".py").is_file() or full.is_dir()
