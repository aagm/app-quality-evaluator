"""Structured parser for JavaScript and TypeScript files.

A small lexer blanks comments and string contents (keeping offsets and newlines), so
braces and keywords inside strings never confuse the structure. Functions are then
found by bracket matching instead of single-line patterns, which covers multi-line
signatures, arrow functions with or without parentheses or braces, hook wrappers
(`useCallback(async (id) => {...})`) and anonymous default exports.
"""

from __future__ import annotations

from bisect import bisect_right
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

IDENT = r"[A-Za-z_$][\w$]*"
STATIC_IMPORT_RE = re.compile(
    r"""(?:^|[;}\n])[ \t]*(?:import|export)\b(?:[^;'"`]*?\bfrom)?\s*(['"])([^'"\n]+)\1""",
    re.MULTILINE,
)
DYNAMIC_IMPORT_RE = re.compile(r"""\b(?:import|require)\(\s*(['"])([^'"\n]+)\1\s*\)""")
INTERFACE_RE = re.compile(rf"^\s*(?:export\s+)?(?:declare\s+)?interface\s+({IDENT})(?:\s*<[^{{]*>)?(?:\s+extends\s+([^{{]+))?\s*\{{")
INTERFACE_METHOD_RE = re.compile(rf"^\s*(?:readonly\s+)?{IDENT}\??\s*(?:<[^>]*>)?\(|:\s*(?:<[^>]*>)?\([^)]*\)\s*=>")
CLASS_RE = re.compile(
    rf"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(abstract\s+)?class\s+({IDENT})"
    rf"(?:\s*<[^{{]*?>)?(?:\s+extends\s+([\w$.]+)(?:<[^{{]*?>)?)?(?:\s+implements\s+([^{{]+))?\s*\{{"
)
FUNCTION_KW_RE = re.compile(rf"\b(?:async\s+)?function\b\s*\*?\s*({IDENT})?\s*(?:<[^>(]*>)?\s*\(")
ARROW_RE = re.compile(r"=>")
METHOD_RE = re.compile(
    rf"^\s*(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set)\s+)*\*?\s*"
    rf"(#?{IDENT})\s*(?:<[^>(]*>)?\s*\("
)
TEST_CALL_RE = re.compile(r"""^\s*(x?it|x?test)(\.(?:skip|only|todo|concurrent))?\s*\(\s*(['"`])((?:(?!\3).)+)\3""")
VAR_NAME_BEFORE_RE = re.compile(
    rf"(?:const|let|var)\s+({IDENT})\s*(?::[^=]+)?=\s*(?:[\w$.]+(?:<[^>]*>)?\(\s*)?(?:async\s*)?$"
)
PROPERTY_NAME_BEFORE_RE = re.compile(rf"(?<![\w$.])({IDENT})\s*[:=]\s*(?:async\s*)?$")
DEFAULT_EXPORT_BEFORE_RE = re.compile(r"export\s+default\s*(?:async\s*)?$")
ANY_TYPE_RE = re.compile(r"(?::\s*any\b|\bas\s+any\b|<any>)")
BRANCH_TOKEN_RE = re.compile(r"\b(?:if|for|while|case|catch)\b|&&|\|\||\?\?|\?(?![.?:)])")
NESTING_OPEN_RE = re.compile(r"\b(?:if|for|while|try|switch)\b")
ASSERTION_RE = re.compile(r"\b(?:expect\s*\(|assert(?:\.\w+)?\s*\()")
TAUTOLOGICAL_EXPECT_RE = re.compile(r"\bexpect\s*\(\s*(?:true|false|1)\s*\)\s*\.\s*toBe\s*\(\s*(?:true|false|1)\s*\)")
MOCK_RE = re.compile(r"\b(?:jest|vi)\.(?:mock|fn|spyOn)\b")
TOKEN_RE = re.compile(r"[A-Za-z_$][\w$]*|\d+|==|!=|<=|>=|&&|\|\||=>|[+\-*/=<>!?:;.,(){}\[\]]")
CONTROL_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "function", "constructor", "super", "await", "new", "typeof"})
EXPRESSION_CONTINUATION = frozenset(".?:&|+-*/=<>")
_BRACKETS = {"(": ")", "{": "}", "[": "]"}


def _blank(chars: list[str], start: int, end: int) -> None:
    """Replace characters in `[start, end)` with spaces, keeping newlines."""
    for idx in range(max(0, start), min(len(chars), end)):
        if chars[idx] != "\n":
            chars[idx] = " "


def _string_end(content: str, start: int, quote: str) -> int:
    """Return the index just past the string literal opened at `start`."""
    idx = start + 1
    while idx < len(content):
        char = content[idx]
        if char == "\\":
            idx += 2
            continue
        if char == quote or (char == "\n" and quote != "`"):
            return idx + 1
        idx += 1
    return len(content)


def mask_source(content: str) -> tuple[str, str]:
    """Return `(without_comments, without_comments_and_string_contents)` with offsets preserved."""
    no_comments, masked = list(content), list(content)
    idx = 0
    while idx < len(content):
        pair = content[idx : idx + 2]
        if pair in ("//", "/*"):
            end = content.find("\n" if pair == "//" else "*/", idx + 2)
            end = len(content) if end == -1 else end + (0 if pair == "//" else 2)
            _blank(no_comments, idx, end)
            _blank(masked, idx, end)
            idx = end
        elif content[idx] in "'\"`":
            end = _string_end(content, idx, content[idx])
            _blank(masked, idx + 1, end - 1)
            idx = end
        else:
            idx += 1
    return "".join(no_comments), "".join(masked)


class _Source:
    """Masked view of a JS/TS file with offset/line helpers and bracket matching."""

    def __init__(self, content: str) -> None:
        self.raw = content
        self.no_comments, self.masked = mask_source(content)
        self.line_starts = [0] + [i + 1 for i, ch in enumerate(content) if ch == "\n"]
        self.masked_lines = self.masked.split("\n")

    def line_of(self, offset: int) -> int:
        """Return the 1-based line containing `offset`."""
        return bisect_right(self.line_starts, offset)

    def line_prefix(self, offset: int) -> str:
        """Return masked text from the start of the line to `offset`."""
        return self.masked[self.line_starts[self.line_of(offset) - 1] : offset]

    def match_forward(self, open_idx: int) -> int:
        """Return the index of the bracket closing the one at `open_idx`."""
        open_ch = self.masked[open_idx]
        close_ch = _BRACKETS[open_ch]
        depth = 0
        for idx in range(open_idx, len(self.masked)):
            ch = self.masked[idx]
            depth += (ch == open_ch) - (ch == close_ch)
            if depth == 0:
                return idx
        return len(self.masked) - 1

    def match_backward(self, close_idx: int) -> int:
        """Return the index of the `(` matching the `)` at `close_idx`."""
        depth = 0
        for idx in range(close_idx, -1, -1):
            ch = self.masked[idx]
            depth += (ch == ")") - (ch == "(")
            if depth == 0:
                return idx
        return 0

    def skip_space(self, idx: int, step: int = 1) -> int:
        """Advance (or rewind) `idx` past whitespace."""
        while 0 <= idx < len(self.masked) and self.masked[idx].isspace():
            idx += step
        return idx

    def block_after_signature(self, close_paren: int) -> int | None:
        """Return the `{` index of a function body after `)`, or None for declarations/overloads."""
        idx, angle = close_paren + 1, 0
        while idx < len(self.masked):
            if self.masked.startswith("=>", idx):
                idx += 2
                continue
            ch = self.masked[idx]
            angle += (ch == "<") - (ch == ">")
            if angle <= 0 and ch in "{;=":
                return idx if ch == "{" else None
            idx += 1
        return None

    def expression_end(self, start: int) -> int:
        """Return the last index of an expression-bodied arrow starting at `start`."""
        depth = 0
        for idx in range(start, len(self.masked)):
            ch = self.masked[idx]
            if ch in ")]}" and depth == 0:
                return idx - 1
            depth += (ch in "([{") - (ch in ")]}")
            if depth == 0 and self._ends_statement(idx):
                return idx - 1
        return len(self.masked) - 1

    def _ends_statement(self, idx: int) -> bool:
        """Return True if the top-level character at `idx` terminates an expression."""
        ch = self.masked[idx]
        if ch != "\n":
            return ch in ";,"
        nxt = self.skip_space(idx + 1)
        return nxt >= len(self.masked) or self.masked[nxt] not in EXPRESSION_CONTINUATION


def _has_preceding_jsdoc(lines: list[str], line_idx: int) -> bool:
    """Check whether a `/** ... */` JSDoc block immediately precedes `line_idx` (0-based)."""
    cursor = line_idx - 1
    while cursor >= 0 and not lines[cursor].strip():
        cursor -= 1
    return cursor >= 0 and lines[cursor].strip().endswith("*/")


def _analyze_js_block(text: str) -> tuple[int, int, int, int, int, int]:
    """Compute `(cyclomatic, cognitive, max_nesting, assertions, tautological, mocks)` for masked code."""
    cyclomatic, cognitive, max_nesting, brace_depth = 1, 0, 0, 0
    assertions = tautological = mocks = 0
    control_depths: list[int] = []
    for stripped in (line.strip() for line in text.split("\n")):
        if not stripped:
            continue
        cyclomatic += len(BRANCH_TOKEN_RE.findall(stripped))
        taut_hits = len(TAUTOLOGICAL_EXPECT_RE.findall(stripped))
        tautological += taut_hits
        assertions += max(0, len(ASSERTION_RE.findall(stripped)) - taut_hits)
        mocks += len(MOCK_RE.findall(stripped))
        if NESTING_OPEN_RE.search(stripped):
            cognitive += 1 + len(control_depths)
            control_depths.append(brace_depth + 1)
            max_nesting = max(max_nesting, len(control_depths))
        brace_depth += stripped.count("{") - stripped.count("}")
        while control_depths and brace_depth < control_depths[-1]:
            control_depths.pop()
    return cyclomatic, cognitive, max_nesting, assertions, tautological, mocks


def _split_params(raw: str) -> list[str]:
    """Split a parameter list on top-level commas (destructuring and generics stay intact)."""
    parts, depth, current = [], 0, []
    for ch in raw:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


def _typed_count(params: list[str]) -> int:
    """Count parameters carrying a top-level type annotation."""
    typed = 0
    for param in params:
        depth = 0
        for ch in param:
            depth += (ch in "([{<") - (ch in ")]}>")
            if ch == ":" and depth == 0:
                typed += 1
                break
    return typed


class JsTsParser(LanguageParser):
    """Comment/string-aware structural parser for JavaScript and TypeScript."""

    def parse(self, scanned: ScannedFile) -> ParsedModule:
        """Extract imports, interfaces, classes, functions and tests from a JS/TS file."""
        src = _Source(scanned.content)
        sloc, comment_lines, normalized = compute_generic_normalized_lines(scanned.lines, ("//",))
        tokens = TOKEN_RE.findall(src.masked)
        module = ParsedModule(
            file=scanned, rel_path=scanned.rel_path, language=scanned.language, category=scanned.category,
            loc=len(scanned.lines), sloc=sloc, comment_lines=comment_lines,
            halstead_volume=len(tokens) * math.log2(max(2, len(set(tokens)))) if tokens else 0.0,
            normalized_lines=normalized, any_type_count=len(ANY_TYPE_RE.findall(src.masked)),
        )
        module.imports = _extract_imports(src, scanned.rel_path)
        module.import_only_lines = len({edge.line for edge in module.imports})
        module.classes = _extract_types(src, scanned.lines)
        functions = _extract_functions(src, scanned.lines) + _extract_methods(src, scanned.lines, module.classes)
        if scanned.category == "test":
            functions += _extract_tests(src, scanned.lines)
        module.functions = sorted(functions, key=lambda fn: fn.line_start)
        return module


def _extract_imports(src: _Source, rel_path: str) -> list[ImportEdge]:
    """Collect static (including multi-line), re-export, dynamic and `require` imports."""
    edges: dict[tuple[str, int], ImportEdge] = {}
    for regex in (STATIC_IMPORT_RE, DYNAMIC_IMPORT_RE):
        for match in regex.finditer(src.no_comments):
            line = src.line_of(match.start(2))
            edges[(match.group(2), line)] = ImportEdge(source_module=rel_path, raw_import=match.group(2), line=line)
    return sorted(edges.values(), key=lambda e: e.line)


def _extract_types(src: _Source, raw_lines: list[str]) -> list[ParsedClass]:
    """Extract classes and behavioural interfaces (data-shape interfaces are not abstractions)."""
    classes: list[ParsedClass] = []
    for idx, line in enumerate(src.masked_lines):
        if (iface := INTERFACE_RE.match(line)) is not None:
            parsed = _build_interface(src, raw_lines, idx, iface)
            if parsed is not None:
                classes.append(parsed)
        elif (cls := CLASS_RE.match(line)) is not None:
            classes.append(_build_class(src, raw_lines, idx, cls))
    return classes


def _span_from_line(src: _Source, line_idx: int) -> tuple[int, int]:
    """Return the `{`..`}` offsets of the block opened on `line_idx` (0-based)."""
    open_idx = src.masked.find("{", src.line_starts[line_idx])
    return open_idx, src.match_forward(open_idx)


def _build_interface(src: _Source, raw_lines: list[str], idx: int, match: re.Match[str]) -> ParsedClass | None:
    """Build a `ParsedClass` for an interface that declares methods (behaviour, not data)."""
    open_idx, close_idx = _span_from_line(src, idx)
    body_lines = src.masked[open_idx + 1 : close_idx].split("\n")
    if not any(INTERFACE_METHOD_RE.search(line) for line in body_lines):
        return None
    return ParsedClass(
        name=match.group(1), line_start=idx + 1, line_end=src.line_of(close_idx),
        bases=[b.strip() for b in (match.group(2) or "").split(",") if b.strip()],
        is_abstract=True, is_interface=True, has_docstring=_has_preceding_jsdoc(raw_lines, idx),
    )


def _build_class(src: _Source, raw_lines: list[str], idx: int, match: re.Match[str]) -> ParsedClass:
    """Build a `ParsedClass` from a class header."""
    _, close_idx = _span_from_line(src, idx)
    bases = [match.group(3).strip()] if match.group(3) else []
    bases += [b.strip().split("<")[0] for b in (match.group(4) or "").split(",") if b.strip()]
    return ParsedClass(
        name=match.group(2), line_start=idx + 1, line_end=src.line_of(close_idx), bases=bases,
        is_abstract=bool(match.group(1)), has_docstring=_has_preceding_jsdoc(raw_lines, idx),
    )


def _callable_name(src: _Source, start: int, own_name: str | None) -> str | None:
    """Derive a function's name from its declaration or the binding it is assigned to."""
    if own_name:
        return own_name
    prefix = src.line_prefix(start)
    for regex in (VAR_NAME_BEFORE_RE, PROPERTY_NAME_BEFORE_RE):
        found = regex.search(prefix)
        if found and found.group(1) not in CONTROL_KEYWORDS:
            return found.group(1)
    return "default" if DEFAULT_EXPORT_BEFORE_RE.search(prefix) else None


def _build_function(src: _Source, raw_lines: list[str], spec: tuple[str, int, int, int, int]) -> ParsedFunction:
    """Build a `ParsedFunction` from `(name, decl_start, params_open, params_close, body_end)`."""
    name, decl_start, open_paren, close_paren, body_end = spec
    raw_params = src.masked[open_paren + 1 : close_paren] if open_paren >= 0 else src.masked[decl_start : close_paren + 1]
    params = _split_params(raw_params)
    between = src.masked[close_paren + 1 : close_paren + 200].split("{")[0].split("=>")[0]
    start_line, end_line = src.line_of(decl_start), src.line_of(body_end)
    cyc, cog, nest, assertions, _, mocks = _analyze_js_block(src.masked[close_paren + 1 : body_end + 1])
    return ParsedFunction(
        name=name, qualname=name, line_start=start_line, line_end=end_line, sloc=max(1, end_line - start_line + 1),
        cyclomatic=cyc, cognitive=cog, max_nesting=nest, param_count=len(params), typed_params=_typed_count(params),
        total_params=len(params), has_return_annotation=":" in between, is_public=not name.startswith(("_", "#")),
        has_docstring=_has_preceding_jsdoc(raw_lines, start_line - 1), assertion_count=assertions, mock_count=mocks,
    )


def _function_keyword_specs(src: _Source) -> list[tuple[str, int, int, int, int]]:
    """Find `function` declarations and expressions that have a body."""
    specs: list[tuple[str, int, int, int, int]] = []
    for match in FUNCTION_KW_RE.finditer(src.masked):
        open_paren = match.end() - 1
        close_paren = src.match_forward(open_paren)
        body_open = src.block_after_signature(close_paren)
        name = _callable_name(src, match.start(), match.group(1))
        if body_open is not None and name:
            specs.append((name, match.start(), open_paren, close_paren, src.match_forward(body_open)))
    return specs


def _arrow_params(src: _Source, arrow_idx: int) -> tuple[int, int, int] | None:
    """Return `(decl_start, params_open, params_close)` for the arrow at `arrow_idx` (`params_open=-1`: bare identifier)."""
    before = src.skip_space(arrow_idx - 1, step=-1)
    if before < 0:
        return None
    if src.masked[before] == ")":
        open_paren = src.match_backward(before)
        return open_paren, open_paren, before
    line_start = src.line_starts[src.line_of(arrow_idx) - 1]
    segment = src.masked[line_start:arrow_idx]
    typed_return = re.search(r"\)\s*:\s*[^=()]*$", segment)
    if typed_return is not None:
        close_paren = line_start + typed_return.start()
        open_paren = src.match_backward(close_paren)
        return open_paren, open_paren, close_paren
    ident = re.search(rf"({IDENT})\s*$", segment)
    if ident is None:
        return None
    return line_start + ident.start(1), -1, line_start + ident.end(1) - 1


def _arrow_specs(src: _Source) -> list[tuple[str, int, int, int, int]]:
    """Find named arrow functions (variables, properties, class fields, hook wrappers)."""
    specs: list[tuple[str, int, int, int, int]] = []
    for match in ARROW_RE.finditer(src.masked):
        params = _arrow_params(src, match.start())
        if params is None:
            continue
        decl_start, open_paren, close_paren = params
        name = _callable_name(src, decl_start, None)
        if not name:
            continue
        body_start = src.skip_space(match.end())
        if body_start < len(src.masked) and src.masked[body_start] == "{":
            body_end = src.match_forward(body_start)
        else:
            body_end = src.expression_end(body_start)
        specs.append((name, decl_start, open_paren, close_paren, body_end))
    return specs


def _extract_functions(src: _Source, raw_lines: list[str]) -> list[ParsedFunction]:
    """Extract top-level and nested named functions (declarations, expressions and arrows)."""
    return [_build_function(src, raw_lines, spec) for spec in _function_keyword_specs(src) + _arrow_specs(src)]


def _extract_methods(src: _Source, raw_lines: list[str], classes: list[ParsedClass]) -> list[ParsedFunction]:
    """Extract class methods declared directly in each class body."""
    methods: list[ParsedFunction] = []
    for cls in (c for c in classes if not c.is_interface):
        class_open, class_close = _span_from_line(src, cls.line_start - 1)
        for line_no in range(cls.line_start + 1, src.line_of(class_close) + 1):
            match = METHOD_RE.match(src.masked_lines[line_no - 1])
            if match is None or match.group(1) in CONTROL_KEYWORDS:
                continue
            line_start = src.line_starts[line_no - 1]
            if src.masked[class_open:line_start].count("{") - src.masked[class_open:line_start].count("}") != 1:
                continue
            open_paren = line_start + match.end() - 1
            close_paren = src.match_forward(open_paren)
            body_open = src.block_after_signature(close_paren)
            if body_open is None:
                continue
            fn = _build_function(src, raw_lines, (match.group(1), line_start, open_paren, close_paren, src.match_forward(body_open)))
            fn.qualname, fn.is_method = f"{cls.name}.{fn.name}", True
            cls.methods.append(fn)
            methods.append(fn)
    return methods


def _extract_tests(src: _Source, raw_lines: list[str]) -> list[ParsedFunction]:
    """Extract `it(...)` / `test(...)` blocks as test functions."""
    tests: list[ParsedFunction] = []
    for idx, raw in enumerate(raw_lines):
        match = TEST_CALL_RE.match(raw)
        if match is None:
            continue
        open_paren = src.line_starts[idx] + raw.index("(")
        end = src.match_forward(open_paren)
        cyc, cog, nest, assertions, tautological, mocks = _analyze_js_block(src.masked[open_paren : end + 1])
        start_line, end_line = idx + 1, src.line_of(end)
        tests.append(
            ParsedFunction(
                name=match.group(4), qualname=match.group(4), line_start=start_line, line_end=end_line,
                sloc=max(1, end_line - start_line + 1), cyclomatic=cyc, cognitive=cog, max_nesting=nest,
                is_test=True, is_skipped=match.group(1).startswith("x") or match.group(2) in (".skip", ".todo"),
                assertion_count=assertions, tautological_assertions=tautological, mock_count=mocks,
            )
        )
    return tests
