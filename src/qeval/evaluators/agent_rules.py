"""Agent-failure rules: defects coding agents commonly leave behind while the build stays green.

- `AGENT-001`: Python file that does not parse (syntax error).
- `AGENT-003`: name used but never defined anywhere in the module (typo or invented helper).
- `AGENT-004`: broad exception silently swallowed (`except Exception: pass`, empty `catch {}`).
- `AGENT-005`: stub left as implementation (`raise NotImplementedError`, `...`, "TODO: implement").
- `AGENT-006`: test that patches the very function it then calls (it tests the mock, not the code).

`AGENT-002` (unresolved imports) lives in `agent_imports.py`.
"""

from __future__ import annotations

import ast
import builtins
import re
from typing import Any, Callable

from qeval.evaluators.agent_common import agent_finding, is_sample_path
from qeval.evaluators.agent_js_imports import JsImportChecker
from qeval.evaluators.agent_py_imports import PythonImportChecker
from qeval.models import Finding, Severity
from qeval.parsers.base import ParsedModule, ProjectContext

PYTHON_IMPLICIT_NAMES: frozenset[str] = frozenset(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__", "__builtins__",
    "__path__", "__annotations__", "__dict__", "__module__", "__qualname__", "__class__", "__debug__",
    "__cached__", "__all__", "_", "reveal_type", "WindowsError",
    # Builtins newer than the interpreter running qeval (e.g. Python 3.15 `frozendict`).
    "frozendict", "PythonFinalizationError", "_IncompleteInputError",
}
JS_LANGUAGES: frozenset[str] = frozenset({"javascript", "typescript"})
DYNAMIC_SCOPE_CALLS: frozenset[str] = frozenset({"globals", "locals", "vars", "exec"})
BROAD_EXCEPTIONS: frozenset[str] = frozenset({"Exception", "BaseException"})
NAME_ERROR_GUARDS: frozenset[str] = frozenset({"NameError"})
ABSTRACT_MARKERS: frozenset[str] = frozenset({"ABC", "ABCMeta", "Protocol"})
STUB_DECORATORS: frozenset[str] = frozenset({"abstractmethod", "overload", "abstractproperty"})
GENERIC_PATCH_NAMES: frozenset[str] = frozenset(
    {"get", "post", "put", "patch", "delete", "run", "open", "read", "write", "call", "now", "today",
     "sleep", "time", "exists", "send", "request", "execute", "__init__", "__call__", "close"}
)
MAX_UNDEFINED_PER_FILE = 10

PENDING_MARKER_RE = re.compile(
    r"(?:#|//)\s*(?:TODO|FIXME|XXX|HACK)\b[:\s-]*(?=[^\n]*\b(?:implement\w*|stub|placeholder|dummy|fake|"
    r"hard-?cod\w*|temporar\w*|for now|por ahora|simulad\w*|mock\w*|real)\b)",
    re.IGNORECASE,
)
JS_EMPTY_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{(?:\s|//[^\n]*|/\*.*?\*/)*\}", re.DOTALL)
JS_SILENT_PROMISE_CATCH_RE = re.compile(
    r"\.catch\(\s*(?:\(\s*\w*\s*\)|\w+)\s*=>\s*(?:\{\s*\}|null|undefined|void 0)\s*\)"
)
JS_NOT_IMPLEMENTED_RE = re.compile(r"throw\s+new\s+\w*Error\(\s*['\"`][^'\"`]*not\s+implemented", re.IGNORECASE)


_finding = agent_finding


def _line_of(content: str, offset: int) -> int:
    """Convert a character offset into a 1-based line number."""
    return content.count("\n", 0, offset) + 1


def _dotted(node: ast.AST) -> str:
    """Resolve `a.b.c` attribute chains to a dotted string."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _leaf(name: str) -> str:
    """Return the last segment of a dotted name."""
    return name.rsplit(".", 1)[-1]


def _const_str(node: ast.AST | None) -> str | None:
    """Return the value of a string constant node."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


# --- AGENT-001: syntax errors -------------------------------------------------------------


def evaluate_syntax_errors(modules: list[ParsedModule]) -> list[Finding]:
    """Flag Python modules that do not parse: nothing else about them can be trusted."""
    return [
        _finding(
            "AGENT-001", Severity.CRITICAL, mod, mod.parse_error_line or 1,
            (
                "Archivo Python no parseable (error de sintaxis)",
                f"{mod.parse_error}. El archivo no se puede importar y el resto del análisis lo ignora.",
                "Corrige el error de sintaxis y ejecuta el archivo o sus tests antes de dar el cambio por terminado.",
            ),
        )
        for mod in modules
        if mod.language == "python" and mod.parse_error
    ]


# --- AGENT-003: undefined names ------------------------------------------------------------


def _strings(*values: object) -> list[str]:
    """Keep only the string values (absent optional names are None)."""
    return [v for v in values if isinstance(v, str)]


_BINDING_EXTRACTORS: dict[str, Callable[[Any], list[str]]] = {
    "Name": lambda n: [n.id] if isinstance(n.ctx, (ast.Store, ast.Del)) else [],
    "Import": lambda n: [(a.asname or a.name).split(".")[0] for a in n.names],
    "ImportFrom": lambda n: [(a.asname or a.name).split(".")[0] for a in n.names],
    "Global": lambda n: list(n.names),
    "Nonlocal": lambda n: list(n.names),
    "FunctionDef": lambda n: [n.name],
    "AsyncFunctionDef": lambda n: [n.name],
    "ClassDef": lambda n: [n.name],
    "arg": lambda n: [n.arg],
    "ExceptHandler": lambda n: _strings(n.name),
    "MatchAs": lambda n: _strings(n.name),
    "MatchStar": lambda n: _strings(n.name),
    "MatchMapping": lambda n: _strings(n.rest),
    "TypeVar": lambda n: _strings(n.name),
    "ParamSpec": lambda n: _strings(n.name),
    "TypeVarTuple": lambda n: _strings(n.name),
}


def _binding_names(node: ast.AST) -> list[str]:
    """Return names that one AST node binds in any scope."""
    extractor = _BINDING_EXTRACTORS.get(type(node).__name__)
    return extractor(node) if extractor is not None else []


def _is_dynamic_node(node: ast.AST) -> bool:
    """Return True for star imports, `globals()`/`exec` calls and assignments into `builtins`."""
    if isinstance(node, ast.ImportFrom):
        return any(a.name == "*" for a in node.names)
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Name) and node.func.id in DYNAMIC_SCOPE_CALLS
    if isinstance(node, ast.Attribute):
        return isinstance(node.ctx, ast.Store) and _dotted(node.value) in ("builtins", "__builtins__")
    return False


def _has_dynamic_scope(tree: ast.Module) -> bool:
    """Return True if the module defines names dynamically (star imports, `globals()`, `exec`)."""
    return any(_is_dynamic_node(node) for node in ast.walk(tree))


def _name_error_guarded_lines(tree: ast.Module) -> set[int]:
    """Return lines inside `try` blocks that handle `NameError` (compatibility shims)."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        for handler in node.handlers:
            types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            if any(isinstance(t, ast.Name) and t.id in NAME_ERROR_GUARDS for t in types):
                start = node.body[0].lineno
                end = node.body[-1].end_lineno or start
                lines.update(range(start, end + 1))
    return lines


def find_undefined_names(tree: ast.Module) -> list[tuple[str, int]]:
    """Return `(name, line)` for loaded names that nothing in the module binds.

    Scoping is intentionally lenient (a name bound anywhere counts as defined), so this
    only fires on names that cannot exist at runtime: typos and invented helpers.
    """
    if _has_dynamic_scope(tree):
        return []
    bound: set[str] = set(PYTHON_IMPLICIT_NAMES)
    for node in ast.walk(tree):
        bound.update(_binding_names(node))
    guarded = _name_error_guarded_lines(tree)
    seen: set[str] = set()
    undefined: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id not in bound
            and node.id not in seen
            and node.lineno not in guarded
        ):
            seen.add(node.id)
            undefined.append((node.id, node.lineno))
    return sorted(undefined, key=lambda item: item[1])


def evaluate_undefined_names(modules: list[ParsedModule]) -> list[Finding]:
    """Flag names that would raise `NameError` when the code path runs."""
    findings: list[Finding] = []
    for mod in modules:
        if not isinstance(mod.ast_tree, ast.Module):
            continue
        for name, line in find_undefined_names(mod.ast_tree)[:MAX_UNDEFINED_PER_FILE]:
            findings.append(
                _finding(
                    "AGENT-003", Severity.HIGH, mod, line,
                    (
                        f"Nombre no definido: `{name}`",
                        f"`{name}` se usa pero no se define, importa ni recibe como parámetro en '{mod.rel_path}'; "
                        "lanzará `NameError` al ejecutarse.",
                        "Corrige la errata o importa/define el símbolo; ejecuta la ruta de código que lo usa.",
                    ),
                )
            )
    return findings


# --- AGENT-004: swallowed exceptions -------------------------------------------------------


def _is_broad_handler(handler: ast.ExceptHandler) -> bool:
    """Return True for bare `except:`, `except Exception` or `except BaseException`."""
    if handler.type is None:
        return True
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(t, ast.Name) and t.id in BROAD_EXCEPTIONS for t in types)


def _is_silent_body(body: list[ast.stmt]) -> bool:
    """Return True if a handler body neither re-raises, logs, nor uses the error."""
    for stmt in body:
        if isinstance(stmt, (ast.Pass, ast.Continue, ast.Break)):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        if isinstance(stmt, ast.Return) and (stmt.value is None or isinstance(stmt.value, ast.Constant)):
            continue
        return False
    return True


def evaluate_swallowed_exceptions(modules: list[ParsedModule]) -> list[Finding]:
    """Flag broad exception handlers that silently discard the error (Python and JS/TS)."""
    findings: list[Finding] = []
    for mod in modules:
        if isinstance(mod.ast_tree, ast.Module):
            findings.extend(_python_swallowed(mod, mod.ast_tree))
        elif mod.language in ("javascript", "typescript"):
            findings.extend(_js_swallowed(mod))
    return findings


def _python_swallowed(mod: ParsedModule, tree: ast.Module) -> list[Finding]:
    """Detect silent broad `except` handlers in one Python module."""
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and _is_broad_handler(node) and _is_silent_body(node.body):
            bare = node.type is None
            findings.append(
                _finding(
                    "AGENT-004", Severity.HIGH if bare else Severity.MEDIUM, mod, node.lineno,
                    (
                        "Excepción amplia silenciada",
                        f"El bloque `{'except:' if bare else 'except Exception'}` de la línea {node.lineno} descarta el error "
                        "sin registrarlo ni propagarlo: los fallos reales quedan ocultos y el código devuelve un valor falso.",
                        "Captura la excepción concreta que esperas, regístrala o propágala; no ocultes errores para que pase CI.",
                    ),
                )
            )
    return findings


def _js_swallowed(mod: ParsedModule) -> list[Finding]:
    """Detect empty `catch {}` blocks and silent promise `.catch(() => {})` handlers."""
    content = mod.file.content
    findings: list[Finding] = []
    for regex in (JS_EMPTY_CATCH_RE, JS_SILENT_PROMISE_CATCH_RE):
        for match in regex.finditer(content):
            line = _line_of(content, match.start())
            findings.append(
                _finding(
                    "AGENT-004", Severity.MEDIUM, mod, line,
                    (
                        "Excepción silenciada (`catch` vacío)",
                        f"El manejador de la línea {line} descarta el error sin registrarlo ni propagarlo.",
                        "Registra o propaga el error, o captura solo el caso esperado.",
                    ),
                )
            )
    return findings


# --- AGENT-005: stubs and pending implementations ------------------------------------------


def _body_without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    """Return a function body without its leading docstring."""
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        return body[1:]
    return body


def _is_declared_stub(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True for `@abstractmethod` / `@overload` functions, whose stub body is intended."""
    return any(_leaf(_dotted(d.func if isinstance(d, ast.Call) else d)) in STUB_DECORATORS for d in fn.decorator_list)


def _stub_statement_kind(stmt: ast.stmt) -> str | None:
    """Describe a lone statement that is only a placeholder."""
    if isinstance(stmt, ast.Raise) and stmt.exc is not None:
        target = stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc
        return "raise NotImplementedError" if _leaf(_dotted(target)) == "NotImplementedError" else None
    is_ellipsis = isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis
    return "..." if is_ellipsis else None


def _stub_kind(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Return a description if the function body is only a stub."""
    if _is_declared_stub(fn):
        return None
    body = _body_without_docstring(fn.body)
    return _stub_statement_kind(body[0]) if len(body) == 1 else None


def _is_abstract_class(cls: ast.ClassDef, subclassed: set[str]) -> bool:
    """Return True if stubs in `cls` are expected (ABC, Protocol, or overridden by subclasses)."""
    if cls.name in subclassed:
        return True
    bases = {_leaf(_dotted(b.value if isinstance(b, ast.Subscript) else b)) for b in cls.bases}
    bases |= {_leaf(_dotted(k.value)) for k in cls.keywords}
    return bool(bases & ABSTRACT_MARKERS)


def _candidate_functions(tree: ast.Module, subclassed: set[str]) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Module functions plus methods of concrete (non-abstract, non-subclassed) classes."""
    funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(node)
        elif isinstance(node, ast.ClassDef) and not _is_abstract_class(node, subclassed):
            funcs.extend(item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)))
    return funcs


def _iter_stub_functions(tree: ast.Module, subclassed: set[str]) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]]:
    """Collect module functions and methods of concrete classes whose body is a stub."""
    return [(fn, kind) for fn in _candidate_functions(tree, subclassed) if (kind := _stub_kind(fn))]


def evaluate_stubs(modules: list[ParsedModule]) -> list[Finding]:
    """Flag stubs presented as finished code and comments admitting a pending implementation."""
    subclassed = {base.rsplit(".", 1)[-1] for mod in modules for cls in mod.classes for base in cls.bases}
    findings: list[Finding] = []
    for mod in modules:
        if isinstance(mod.ast_tree, ast.Module):
            for fn, kind in _iter_stub_functions(mod.ast_tree, subclassed):
                findings.append(
                    _finding(
                        "AGENT-005", Severity.MEDIUM, mod, fn.lineno,
                        (
                            f"Función sin implementar (`{kind}`)",
                            f"'{fn.name}' solo contiene `{kind}` y no pertenece a una clase abstracta: "
                            "la funcionalidad falta aunque los tests puedan pasar.",
                            "Implementa la función o elimínala; si es una interfaz, decórala con `@abstractmethod`.",
                        ),
                    )
                )
        elif mod.language in ("javascript", "typescript"):
            findings.extend(_js_not_implemented(mod))
        findings.extend(_pending_markers(mod))
    return findings


def _js_not_implemented(mod: ParsedModule) -> list[Finding]:
    """Detect `throw new Error("Not implemented")` stubs in JS/TS."""
    content = mod.file.content
    return [
        _finding(
            "AGENT-005", Severity.MEDIUM, mod, _line_of(content, m.start()),
            (
                "Función sin implementar (`throw new Error('Not implemented')`)",
                "La función lanza 'not implemented': la funcionalidad falta.",
                "Implementa la función o elimínala.",
            ),
        )
        for m in JS_NOT_IMPLEMENTED_RE.finditer(content)
    ]


def _pending_markers(mod: ParsedModule) -> list[Finding]:
    """Detect `TODO: implement` / placeholder comments left in production code."""
    findings: list[Finding] = []
    for idx, line in enumerate(mod.file.lines, start=1):
        if PENDING_MARKER_RE.search(line):
            findings.append(
                _finding(
                    "AGENT-005", Severity.LOW, mod, idx,
                    (
                        "Implementación pendiente o provisional",
                        f"Comentario en la línea {idx}: `{line.strip()[:100]}`.",
                        "Completa la implementación o registra la tarea fuera del código antes de dar el cambio por terminado.",
                    ),
                )
            )
    return findings


# --- AGENT-006: tests that mock their own subject ------------------------------------------


def _origin_pairs(node: ast.AST) -> list[tuple[str, str]]:
    """`(local_name, dotted_origin)` pairs bound by one import statement."""
    if isinstance(node, ast.Import):
        return [(a.asname or a.name.split(".")[0], a.name if a.asname else a.name.split(".")[0]) for a in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        return [(a.asname or a.name, f"{node.module}.{a.name}") for a in node.names]
    return []


def _import_origins(tree: ast.Module) -> dict[str, str]:
    """Map names bound by imports in a test module to the dotted object they refer to."""
    return dict(pair for node in ast.walk(tree) for pair in _origin_pairs(node))


def _resolve_dotted(dotted: str, origins: dict[str, str]) -> str:
    """Expand the first segment of `dotted` through the module's imports."""
    head, _, rest = dotted.partition(".")
    base = origins.get(head, head)
    return f"{base}.{rest}" if rest else base


def _object_attr_target(obj: ast.AST, attr_node: ast.AST, origins: dict[str, str]) -> str | None:
    """Return `module.attr` for `patch.object(obj, "attr")` / `monkeypatch.setattr(obj, "attr", v)`."""
    attr = _const_str(attr_node)
    obj_name = _dotted(obj)
    return f"{_resolve_dotted(obj_name, origins)}.{attr}" if attr and obj_name else None


def patch_target(node: ast.AST, origins: dict[str, str]) -> str | None:
    """Return the full dotted object a `patch`/`patch.object`/`monkeypatch.setattr` call replaces."""
    if not isinstance(node, ast.Call) or not node.args:
        return None
    name = _dotted(node.func)
    if _leaf(name) == "patch":
        return _const_str(node.args[0])
    if name.endswith("patch.object") and len(node.args) >= 2:
        return _object_attr_target(node.args[0], node.args[1], origins)
    return _setattr_target(node.args, origins) if name.endswith("monkeypatch.setattr") else None


def _setattr_target(args: list[ast.expr], origins: dict[str, str]) -> str | None:
    """Target of `monkeypatch.setattr(obj, "name", value)` or `monkeypatch.setattr("a.b", value)`."""
    if len(args) >= 3:
        return _object_attr_target(args[0], args[1], origins)
    target = _const_str(args[0]) if len(args) == 2 else None
    return target if target and "." in target else None


def _same_object(called: str, target: str) -> bool:
    """Return True if a resolved call and a patch target name the same `module.function`."""
    if called == target:
        return True
    shorter, longer = sorted((called, target), key=len)
    return "." in shorter and longer.endswith("." + shorter)


def _patch_sites(fn: ast.FunctionDef | ast.AsyncFunctionDef, origins: dict[str, str]) -> tuple[list[tuple[str, int]], set[int]]:
    """Return `(target, active_from_line)` per patch (decorators included) and ids of nodes inside patch calls."""
    sites: list[tuple[str, int]] = []
    excluded: set[int] = set()
    for node in ast.walk(fn):
        target = patch_target(node, origins)
        if target and _leaf(target) not in GENERIC_PATCH_NAMES:
            sites.append((target, getattr(node, "lineno", 0)))
            excluded.update(id(sub) for sub in ast.walk(node))
    return sites, excluded


def mocked_subject_calls(fn: ast.FunctionDef | ast.AsyncFunctionDef, origins: dict[str, str]) -> list[tuple[str, int]]:
    """Return `(name, line)` where a test calls, after patching it, the very object it patched."""
    sites, excluded = _patch_sites(fn, origins)
    hits: list[tuple[str, int]] = []
    reported: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call) or id(node) in excluded:
            continue
        called = _resolve_dotted(_dotted(node.func), origins)
        for target, active_from in sites:
            if target not in reported and node.lineno > active_from and _same_object(called, target):
                hits.append((_leaf(target), node.lineno))
                reported.add(target)
    return hits


def evaluate_mocked_subjects(test_modules: list[ParsedModule]) -> list[Finding]:
    """Flag tests that replace a function with a mock and then call that same mock."""
    findings: list[Finding] = []
    for mod in test_modules:
        if not isinstance(mod.ast_tree, ast.Module) or is_sample_path(mod.rel_path):
            continue
        origins = _import_origins(mod.ast_tree)
        tests = [n for n in ast.walk(mod.ast_tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]
        for fn in tests:
            for name, line in mocked_subject_calls(fn, origins):
                findings.append(
                    _finding(
                        "AGENT-006", Severity.HIGH, mod, line,
                        (
                            "Test que mockea su propio sujeto",
                            f"'{fn.name}' parchea `{name}` y después llama a ese mismo `{name}`: verifica el mock, no el código real.",
                            "Mockea solo las dependencias externas del código bajo prueba y llama a la implementación real.",
                        ),
                    )
                )
    return findings


def evaluate_unresolved_imports(context: ProjectContext, modules: list[ParsedModule]) -> list[Finding]:
    """`AGENT-002`: run the Python and JS/TS import resolvers over `modules`."""
    checkers: dict[str, PythonImportChecker | JsImportChecker] = {}
    if any(m.language == "python" for m in modules):
        checkers["python"] = PythonImportChecker(context)
    if any(m.language in JS_LANGUAGES for m in modules):
        checkers["js"] = JsImportChecker(context)
    return [
        finding
        for mod in modules
        if (checker := checkers.get("js" if mod.language in JS_LANGUAGES else mod.language)) is not None
        for finding in checker.check(mod)
    ]


def evaluate_agent_maintainability_rules(context: ProjectContext) -> list[Finding]:
    """Run `AGENT-001`..`AGENT-005` over the project (documentation and fixture trees excluded)."""
    all_modules = [m for m in context.source_modules + context.test_modules if not is_sample_path(m.rel_path)]
    sources = [m for m in context.source_modules if not is_sample_path(m.rel_path)]
    findings = evaluate_syntax_errors(all_modules)
    findings.extend(evaluate_unresolved_imports(context, all_modules))
    findings.extend(evaluate_undefined_names(all_modules))
    findings.extend(evaluate_swallowed_exceptions(sources))
    findings.extend(evaluate_stubs(sources))
    return findings
