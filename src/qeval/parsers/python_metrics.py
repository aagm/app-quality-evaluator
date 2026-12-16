"""Advanced Python AST helpers: LCOM4 cohesion, dead-code symbols, and Type-2 structural clones."""

from __future__ import annotations

import ast
from collections import deque
import io
import tokenize


def _collect_self_calls(
    method_node: ast.FunctionDef | ast.AsyncFunctionDef,
    sibling_names: set[str],
) -> tuple[set[str], set[int]]:
    """Collect `self.<sibling>()` call names and AST ids of call targets inside a method."""
    calls: set[str] = set()
    call_func_ids: set[int] = set()
    for node in ast.walk(method_node):
        if not isinstance(node, ast.Call):
            continue
        call_func_ids.add(id(node.func))
        func = node.func
        is_self_call = (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "self"
            and func.attr in sibling_names
        )
        if is_self_call and isinstance(func, ast.Attribute):
            calls.add(func.attr)
    return calls, call_func_ids


def _collect_self_attrs(
    method_node: ast.FunctionDef | ast.AsyncFunctionDef,
    call_func_ids: set[int],
) -> set[str]:
    """Collect `self.<attr>` attribute names excluding method-call targets."""
    attrs: set[str] = set()
    for node in ast.walk(method_node):
        if not isinstance(node, ast.Attribute) or id(node) in call_func_ids:
            continue
        if isinstance(node.value, ast.Name) and node.value.id == "self":
            attrs.add(node.attr)
    return attrs


def _link_shared_attr_methods(
    names: list[str],
    attrs_by_method: dict[str, set[str]],
    adj: dict[str, set[str]],
) -> None:
    """Connect pairs of methods in `adj` that read/write at least one common `self` attribute."""
    for idx, left in enumerate(names):
        for right in names[idx + 1 :]:
            if attrs_by_method[left] & attrs_by_method[right]:
                adj[left].add(right)
                adj[right].add(left)


def _bfs_visit(start: str, adj: dict[str, set[str]], visited: set[str]) -> None:
    """Mark all methods reachable from `start` in the LCOM4 undirected graph."""
    queue: deque[str] = deque([start])
    visited.add(start)
    while queue:
        cur = queue.popleft()
        for nxt in adj[cur]:
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)


def _count_connected_components(names: list[str], adj: dict[str, set[str]]) -> int:
    """Count connected components across `names` in an undirected graph `adj`."""
    visited: set[str] = set()
    components = 0
    for name in names:
        if name in visited:
            continue
        components += 1
        _bfs_visit(name, adj, visited)
    return components


def compute_class_lcom4(class_node: ast.ClassDef) -> tuple[int, int]:
    """Compute `(lcom4_components, instance_attr_count)` for a Python class."""
    methods = [
        item
        for item in class_node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("__")
    ]
    if len(methods) < 2:
        return 1, 0

    method_names = {m.name for m in methods}
    adj: dict[str, set[str]] = {m.name: set() for m in methods}
    attrs_by_method: dict[str, set[str]] = {}
    all_attrs: set[str] = set()

    for method in methods:
        calls, call_ids = _collect_self_calls(method, method_names)
        attrs = _collect_self_attrs(method, call_ids)
        attrs_by_method[method.name] = attrs
        all_attrs.update(attrs)
        for callee in calls - {method.name}:
            adj[method.name].add(callee)
            adj[callee].add(method.name)

    names = list(method_names)
    _link_shared_attr_methods(names, attrs_by_method, adj)
    return _count_connected_components(names, adj), len(all_attrs)


class _ReferenceCollector(ast.NodeVisitor):
    """Collect referenced names/attributes excluding self-recursion inside private functions."""

    def __init__(self) -> None:
        self.references: set[str] = set()
        self._func_stack: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        self._func_stack.append(node.name)
        for stmt in node.body:
            self.visit(stmt)
        self._func_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)  # type: ignore[arg-type]

    def visit_Name(self, node: ast.Name) -> None:
        is_self_rec = bool(self._func_stack and node.id == self._func_stack[-1])
        if isinstance(node.ctx, ast.Load) and not is_self_rec:
            self.references.add(node.id)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if not (self._func_stack and node.attr == self._func_stack[-1]):
            self.references.add(node.attr)
        self.generic_visit(node)

    def visit_alias(self, node: ast.alias) -> None:
        self.references.add(node.name.split(".")[-1])
        if node.asname:
            self.references.add(node.asname)


def _is_unannotated_private_def(node: ast.stmt) -> bool:
    """Return True if `node` is an undecorated single-underscore def/async def/class."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    return node.name.startswith("_") and not node.name.startswith("__") and not node.decorator_list


def _collect_defined_private_symbols(tree: ast.Module) -> list[tuple[str, int]]:
    """Collect module-level and method-level single-underscore private symbol definitions."""
    defined: list[tuple[str, int]] = []
    for node in tree.body:
        if _is_unannotated_private_def(node):
            defined.append((node.name, node.lineno))  # type: ignore[union-attr]
        if isinstance(node, ast.ClassDef):
            defined.extend(
                (item.name, item.lineno)
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_unannotated_private_def(item)
            )
    return defined


def extract_dead_code_info(
    tree: ast.Module,
    category: str,
) -> tuple[list[tuple[str, int]], set[str]]:
    """Extract `(defined_private_symbols, referenced_symbols)` for `MAINT-005`."""
    collector = _ReferenceCollector()
    collector.visit(tree)
    if category != "source":
        return [], collector.references
    return _collect_defined_private_symbols(tree), collector.references


def _function_param_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Return non-self/cls parameter names declared on a function AST node."""
    args = list(fn.args.posonlyargs) + list(fn.args.args) + list(fn.args.kwonlyargs)
    return [arg.arg for arg in args if arg.arg not in ("self", "cls")]


def _collect_local_variables(tree: ast.Module) -> set[str]:
    """Gather local variable and parameter identifiers suitable for Type-2 normalization."""
    locals_set: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            locals_set.update(_function_param_names(node))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id not in ("self", "cls"):
            locals_set.add(node.id)
    return locals_set


def _canonicalize_token(
    tokens: list[tokenize.TokenInfo],
    idx: int,
    local_vars: set[str],
    paren_depth: int,
) -> str:
    """Return canonical representation (`$ID`, `$NUM`, or raw string) for a token."""
    tok = tokens[idx]
    prev_str = tokens[idx - 1].string if idx > 0 else ""
    next_str = tokens[idx + 1].string if idx + 1 < len(tokens) else ""
    is_kwarg = paren_depth > 0 and next_str == "="
    if tok.type == tokenize.NAME and tok.string in local_vars and prev_str != "." and not is_kwarg:
        return "$ID"
    if tok.type == tokenize.NUMBER:
        return "$NUM"
    return tok.string


def _format_structural_line(tokens: list[tokenize.TokenInfo], local_vars: set[str]) -> str:
    """Canonicalize local variable names and numeric literals inside one line of tokens."""
    parts: list[str] = []
    paren_depth = 0
    for idx, tok in enumerate(tokens):
        if tok.string in ("(", "["):
            paren_depth += 1
        elif tok.string in (")", "]"):
            paren_depth = max(0, paren_depth - 1)
        parts.append(_canonicalize_token(tokens, idx, local_vars, paren_depth))
    return " ".join(parts).strip()


_IGNORED_TOKEN_TYPES = frozenset(
    {
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.COMMENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)


def _group_tokens_by_line(content: str) -> dict[int, list[tokenize.TokenInfo]]:
    """Tokenize Python source into per-line non-docstring/non-comment token lists."""
    by_line: dict[int, list[tokenize.TokenInfo]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(content).readline):
            if tok.type in _IGNORED_TOKEN_TYPES:
                continue
            if tok.type == tokenize.STRING and tok.string.startswith(('"""', "'''")):
                continue
            by_line.setdefault(tok.start[0], []).append(tok)
    except (tokenize.TokenError, IndentationError):
        return {}
    return by_line


def compute_python_structural_lines(content: str, tree: ast.Module) -> list[tuple[int, str]]:
    """Build Type-2 canonicalized lines preserving control structure while masking local names."""
    by_line = _group_tokens_by_line(content)
    if not by_line:
        return []
    local_vars = _collect_local_variables(tree)
    structural: list[tuple[int, str]] = []
    for line_no in sorted(by_line):
        toks = by_line[line_no]
        if toks and toks[0].string in ("import", "from"):
            continue
        rendered = _format_structural_line(toks, local_vars)
        if len(rendered) >= 6:
            structural.append((line_no, rendered))
    return structural
