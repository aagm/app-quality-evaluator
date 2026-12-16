"""AST-powered Python parser extracting complexity, architecture, typing, and test metrics."""

from __future__ import annotations

import ast
import io
import math
import tokenize

from qeval.parsers.base import (
    ImportEdge,
    LanguageParser,
    ParsedClass,
    ParsedFunction,
    ParsedModule,
    normalize_code_line,
)
from qeval.parsers.python_metrics import (
    compute_class_lcom4,
    compute_python_structural_lines,
    extract_dead_code_info,
)
from qeval.scanner import ScannedFile

ABSTRACT_BASES = frozenset({"ABC", "ABCMeta", "Protocol"})
SKIP_DECORATOR_KEYWORDS = ("skip", "skipif", "xfail")
MOCK_IDENTIFIERS = frozenset({"patch", "Mock", "MagicMock", "AsyncMock", "monkeypatch"})
ASSERT_METHODS = frozenset(
    {
        "assertEqual",
        "assertNotEqual",
        "assertTrue",
        "assertFalse",
        "assertIs",
        "assertIsNone",
        "assertIn",
        "assertRaises",
        "assertAlmostEqual",
        "assert_called",
        "assert_called_once",
        "assert_called_with",
        "assert_called_once_with",
        "assert_not_called",
    }
)


def _is_assertion_call(leaf: str) -> bool:
    """unittest `assert*` methods (assertRaisesRegex, assertGreater...) and mock `assert_*` checks."""
    return leaf in ASSERT_METHODS or (leaf.startswith("assert") and len(leaf) > len("assert"))


def _extract_name(node: ast.AST) -> str:
    """Resolve simple attribute/name AST nodes to a dotted string."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _extract_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    if isinstance(node, ast.Subscript):
        return _extract_name(node.value)
    if isinstance(node, ast.Call):
        return _extract_name(node.func)
    return ""


def _decorator_names(decorators: list[ast.expr]) -> list[str]:
    """Return dotted names of all decorators on a class or function."""
    return [_extract_name(dec) for dec in decorators if _extract_name(dec)]


def _has_docstring(body: list[ast.stmt]) -> bool:
    """Check whether an AST body begins with a string docstring."""
    if not body:
        return False
    first = body[0]
    return (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    )


def _process_token(
    tok: tokenize.TokenInfo,
    code_lines: set[int],
    comment_lines: set[int],
    operators: list[str],
    operands: list[str],
) -> None:
    """Classify a single Python token into line sets and Halstead buckets."""
    if tok.type == tokenize.COMMENT:
        comment_lines.add(tok.start[0])
    elif tok.type == tokenize.STRING and tok.string.startswith(('"""', "'''")):
        comment_lines.update(range(tok.start[0], tok.end[0] + 1))
    elif tok.type in (tokenize.OP, tokenize.NAME, tokenize.NUMBER, tokenize.STRING):
        code_lines.add(tok.start[0])
        target = operators if tok.type == tokenize.OP else operands
        target.append(tok.string)


def _build_normalized_lines(raw_lines: list[str], code_lines: set[int]) -> list[tuple[int, str]]:
    """Build normalized non-import code lines for DRY clone detection."""
    normalized: list[tuple[int, str]] = []
    for line_no in sorted(code_lines):
        if not (1 <= line_no <= len(raw_lines)):
            continue
        norm = normalize_code_line(raw_lines[line_no - 1])
        if len(norm) >= 5 and not norm.startswith(("import ", "from ")):
            normalized.append((line_no, norm))
    return normalized


def _count_python_lines_and_tokens(content: str) -> tuple[int, int, int, float, list[tuple[int, str]]]:
    """Compute LOC, SLOC, comment lines, Halstead volume, and normalized lines via `tokenize`."""
    raw_lines = content.splitlines()
    code_lines: set[int] = set()
    comment_lines: set[int] = set()
    operators: list[str] = []
    operands: list[str] = []

    try:
        for tok in tokenize.generate_tokens(io.StringIO(content).readline):
            _process_token(tok, code_lines, comment_lines, operators, operands)
    except (tokenize.TokenError, IndentationError):
        pass

    pure_comments = comment_lines - code_lines
    sloc = len(code_lines) if code_lines else sum(1 for ln in raw_lines if ln.strip())
    n_total = len(operators) + len(operands)
    vocab = max(2, len(set(operators)) + len(set(operands)))
    halstead = n_total * math.log2(vocab) if n_total > 0 else 0.0
    return len(raw_lines), sloc, len(pure_comments), halstead, _build_normalized_lines(raw_lines, code_lines)


class _FunctionComplexityVisitor(ast.NodeVisitor):
    """Compute McCabe cyclomatic complexity, cognitive complexity, nesting, and test metrics."""

    def __init__(self) -> None:
        self.cyclomatic = 1
        self.cognitive = 0
        self.max_nesting = 0
        self.assertion_count = 0
        self.tautological_assertions = 0
        self.has_sleep_call = False
        self.mock_count = 0
        self.nested_nodes: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        self._nesting = 0

    def _visit_nested_branch(self, node: ast.AST, extra_cyclomatic: int = 1) -> None:
        self.cyclomatic += extra_cyclomatic
        self.cognitive += 1 + self._nesting
        self._nesting += 1
        self.max_nesting = max(self.max_nesting, self._nesting)
        self.generic_visit(node)
        self._nesting -= 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.nested_nodes.append(node)
        self._nesting += 1
        self.max_nesting = max(self.max_nesting, self._nesting)
        self.generic_visit(node)
        self._nesting -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)  # type: ignore[arg-type]

    def visit_If(self, node: ast.If) -> None:
        self._visit_nested_branch(node, extra_cyclomatic=1)

    def visit_For(self, node: ast.For) -> None:
        self._visit_nested_branch(node, extra_cyclomatic=1)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_nested_branch(node, extra_cyclomatic=1)

    def visit_While(self, node: ast.While) -> None:
        self._visit_nested_branch(node, extra_cyclomatic=1)

    def visit_Try(self, node: ast.Try) -> None:
        self.cognitive += 1 + self._nesting
        self._nesting += 1
        self.max_nesting = max(self.max_nesting, self._nesting)
        self.generic_visit(node)
        self._nesting -= 1

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self.cyclomatic += 1
        self.generic_visit(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.cyclomatic += 1
        self.cognitive += 1
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self.cyclomatic += max(1, len(node.values) - 1)
        self.cognitive += 1
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.cyclomatic += 1 + len(node.ifs)
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        if isinstance(node.test, ast.Constant) and bool(node.test.value):
            self.tautological_assertions += 1
        else:
            self.assertion_count += 1
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        call_name = _extract_name(node.func)
        leaf = call_name.split(".")[-1]
        if _is_assertion_call(leaf) or call_name.endswith("pytest.raises") or leaf == "raises":
            self.assertion_count += 1
        if leaf in MOCK_IDENTIFIERS or "patch" in call_name.split("."):
            self.mock_count += 1
        if call_name == "time.sleep":
            self.has_sleep_call = True
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in MOCK_IDENTIFIERS:
            self.mock_count += 1


def _is_abstract_method_body(body: list[ast.stmt], decorators: list[str]) -> bool:
    """Determine if a Python function/method is abstract or stub-only."""
    if any(dec.endswith("abstractmethod") for dec in decorators):
        return True
    effective = body[1:] if _has_docstring(body) else body
    if len(effective) != 1:
        return False
    stmt = effective[0]
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
        return stmt.value.value is Ellipsis
    if isinstance(stmt, ast.Raise) and isinstance(stmt.exc, ast.Call):
        return _extract_name(stmt.exc.func) == "NotImplementedError"
    return False


def _is_pass_through_method(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Detect whether a method is a trivial 1-statement delegation wrapper."""
    effective = node.body[1:] if _has_docstring(node.body) else node.body
    if len(effective) != 1:
        return False
    stmt = effective[0]
    expr = stmt.value if isinstance(stmt, (ast.Return, ast.Expr)) else None
    if isinstance(expr, ast.Await):
        expr = expr.value
    if not isinstance(expr, ast.Call):
        return False
    target = _extract_name(expr.func)
    return target.startswith("self.") and target.count(".") >= 2


def _count_params(node: ast.FunctionDef | ast.AsyncFunctionDef, is_method: bool) -> tuple[int, int, int]:
    """Return `(param_count, typed_params, total_params)` excluding `self`/`cls`."""
    args = node.args
    all_args = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
    if args.vararg:
        all_args.append(args.vararg)
    if args.kwarg:
        all_args.append(args.kwarg)
    if is_method and all_args and all_args[0].arg in ("self", "cls"):
        all_args = all_args[1:]
    typed = sum(1 for arg in all_args if arg.annotation is not None)
    return len(all_args), typed, len(all_args)


def _parse_function_single(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual_prefix: str = "",
    is_method: bool = False,
    is_nested: bool = False,
) -> tuple[ParsedFunction, list[ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Build a `ParsedFunction` and return its nested AST function nodes."""
    decorators = _decorator_names(node.decorator_list)
    visitor = _FunctionComplexityVisitor()
    for stmt in node.body:
        visitor.visit(stmt)

    line_start = node.lineno
    line_end = node.end_lineno or node.lineno
    sloc = max(1, line_end - line_start + 1)
    param_count, typed_params, total_params = _count_params(node, is_method=is_method)
    mock_decs = sum(1 for dec in decorators if "patch" in dec)
    is_skipped = any(any(kw in dec.lower() for kw in SKIP_DECORATOR_KEYWORDS) for dec in decorators)
    qualname = f"{qual_prefix}.{node.name}" if qual_prefix else node.name

    parsed = ParsedFunction(
        name=node.name, qualname=qualname, line_start=line_start, line_end=line_end, sloc=sloc,
        cyclomatic=visitor.cyclomatic, cognitive=visitor.cognitive, max_nesting=visitor.max_nesting,
        param_count=param_count, typed_params=typed_params, total_params=total_params,
        has_return_annotation=node.returns is not None, has_docstring=_has_docstring(node.body),
        is_public=not node.name.startswith("_"), is_method=is_method,
        is_abstract=_is_abstract_method_body(node.body, decorators),
        is_pass_through=is_method and _is_pass_through_method(node),
        is_test=node.name.startswith("test_") and not is_nested, is_skipped=is_skipped,
        is_nested=is_nested, assertion_count=visitor.assertion_count,
        tautological_assertions=visitor.tautological_assertions,
        has_sleep_call=visitor.has_sleep_call, mock_count=visitor.mock_count + mock_decs,
    )
    return parsed, visitor.nested_nodes


def _parse_function_with_nested(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual_prefix: str = "",
    is_method: bool = False,
    include_nested: bool = True,
) -> list[ParsedFunction]:
    """Parse a function and append complex nested functions (`sloc >= 10` or `CC > 5`)."""
    outer, nested_nodes = _parse_function_single(node, qual_prefix=qual_prefix, is_method=is_method)
    result = [outer]
    if not include_nested or outer.is_test:
        return result
    for sub in nested_nodes:
        sub_parsed, _ = _parse_function_single(sub, qual_prefix=outer.qualname, is_nested=True)
        if sub_parsed.sloc >= 10 or sub_parsed.cyclomatic > 5:
            result.append(sub_parsed)
    return result


def _parse_class(node: ast.ClassDef, include_nested: bool = True) -> ParsedClass:
    """Build a `ParsedClass` and its nested methods from a Python `ast.ClassDef`."""
    bases = [_extract_name(base) for base in node.bases if _extract_name(base)]
    methods = [
        fn
        for item in node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        for fn in _parse_function_with_nested(item, qual_prefix=node.name, is_method=True, include_nested=include_nested)
    ]
    base_leaves = {base.split(".")[-1] for base in bases}
    is_protocol = "Protocol" in base_leaves
    is_abstract = bool(base_leaves & ABSTRACT_BASES) or any(m.is_abstract for m in methods)

    non_dunder = [m for m in methods if not m.name.startswith("__") and not m.is_nested]
    pass_count = sum(1 for m in non_dunder if m.is_pass_through)
    is_pass_through = len(non_dunder) >= 3 and (pass_count / len(non_dunder)) >= 0.8
    lcom4, attr_count = compute_class_lcom4(node)

    return ParsedClass(
        name=node.name, line_start=node.lineno, line_end=node.end_lineno or node.lineno,
        bases=bases, is_abstract=is_abstract, is_interface=is_protocol, is_protocol=is_protocol,
        is_public=not node.name.startswith("_"), has_docstring=_has_docstring(node.body),
        methods=methods, is_pass_through=is_pass_through,
        lcom4=lcom4, instance_attrs_count=attr_count,
    )


def _format_from_import(node: ast.ImportFrom, alias_name: str) -> str:
    """Format an `ast.ImportFrom` alias into a normalized dotted target string."""
    dots = "." * node.level
    mod = node.module or ""
    if alias_name == "*":
        return f"{dots}{mod}"
    return f"{dots}{mod}.{alias_name}" if mod else f"{dots}{alias_name}"


def _node_import_edges(node: ast.AST, rel_path: str) -> tuple[list[ImportEdge], int]:
    """Extract `ImportEdge` objects and line count from one AST import node."""
    if isinstance(node, ast.Import):
        span = (node.end_lineno or node.lineno) - node.lineno + 1
        return [ImportEdge(source_module=rel_path, raw_import=a.name, line=node.lineno) for a in node.names], span
    if isinstance(node, ast.ImportFrom):
        span = (node.end_lineno or node.lineno) - node.lineno + 1
        edges = [
            ImportEdge(source_module=rel_path, raw_import=raw, line=node.lineno)
            for alias in node.names
            if (raw := _format_from_import(node, alias.name)).strip(".")
        ]
        return edges, span
    return [], 0


def _extract_imports(tree: ast.Module, rel_path: str) -> tuple[list[ImportEdge], int]:
    """Collect import edges and count lines occupied solely by imports."""
    edges: list[ImportEdge] = []
    import_lines = 0
    for node in ast.walk(tree):
        node_edges, span = _node_import_edges(node, rel_path)
        edges.extend(node_edges)
        import_lines += span
    return edges, import_lines


class PythonParser(LanguageParser):
    """AST-powered Python source and test parser."""

    def parse(self, scanned: ScannedFile) -> ParsedModule:
        """Parse Python code into functions, classes, imports, and complexity metrics."""
        loc, sloc, comment_lines, halstead, normalized = _count_python_lines_and_tokens(scanned.content)
        module = ParsedModule(
            file=scanned, rel_path=scanned.rel_path, language=scanned.language,
            category=scanned.category, loc=loc, sloc=sloc, comment_lines=comment_lines,
            halstead_volume=halstead, normalized_lines=normalized,
        )
        try:
            tree = ast.parse(scanned.content, filename=scanned.rel_path)
        except SyntaxError as exc:
            module.parse_error = f"SyntaxError en línea {exc.lineno}: {exc.msg}"
            module.parse_error_line = exc.lineno
            return module

        module.ast_tree = tree
        module.has_module_docstring = _has_docstring(tree.body)
        module.imports, module.import_only_lines = _extract_imports(tree, scanned.rel_path)
        module.structural_lines = compute_python_structural_lines(scanned.content, tree)
        module.defined_private_symbols, module.referenced_symbols = extract_dead_code_info(tree, scanned.category)

        include_nested = scanned.category == "source"
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                module.functions.extend(_parse_function_with_nested(node, include_nested=include_nested))
            elif isinstance(node, ast.ClassDef):
                cls = _parse_class(node, include_nested=include_nested)
                module.classes.append(cls)
                module.functions.extend(cls.methods)

        return module
