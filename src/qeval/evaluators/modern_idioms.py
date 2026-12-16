"""Modern code idioms, Python/JS deprecation checks, and SDK migration rules (`MAINT-006`)."""

from __future__ import annotations

import ast
import re

from qeval.models import Finding, Severity
from qeval.parsers.base import ParsedModule, ProjectContext

_LEGACY_TYPING_NAMES = frozenset({"List", "Dict", "Tuple", "Set", "FrozenSet", "Optional", "Union"})
_JS_VAR_RE = re.compile(r"^\s*(?:export\s+)?var\s+[A-Za-z_$]")


def _dotted_name(node: ast.AST) -> str:
    """Resolve an AST Name/Attribute/Call target into a dotted identifier."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return ""


def _decorator_finding(dec: ast.expr, rel_path: str) -> Finding | None:
    """Detect deprecated Pydantic v1 and FastAPI `on_event` decorators."""
    full_name = _dotted_name(dec)
    leaf = full_name.split(".")[-1] if full_name else ""
    line = getattr(dec, "lineno", 1)
    if leaf in ("validator", "root_validator"):
        return Finding(
            rule_id="MAINT-006",
            pillar="maintainability",
            severity=Severity.MEDIUM,
            title="Decorador Pydantic v1 deprecado (`@validator`/`@root_validator`)",
            message=f"Uso de `@{leaf}` en '{rel_path}:{line}'; obsoleto en Pydantic v2.",
            file_path=rel_path,
            line_start=line,
            line_end=line,
            recommendation="Migra a `@field_validator` o `@model_validator(mode='after')`.",
        )
    if leaf == "on_event" and full_name.endswith(".on_event"):
        return Finding(
            rule_id="MAINT-006",
            pillar="maintainability",
            severity=Severity.MEDIUM,
            title="Hook `@app.on_event` deprecado en FastAPI",
            message=f"`@{full_name}` en '{rel_path}:{line}' está deprecado en versiones actuales de FastAPI.",
            file_path=rel_path,
            line_start=line,
            line_end=line,
            recommendation="Sustituye por un context manager `@asynccontextmanager async def lifespan(app)`.",
        )
    return None


class _PythonModernIdiomsVisitor(ast.NodeVisitor):
    """AST visitor detecting deprecated Python idioms and legacy SDK imports."""

    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.findings: list[Finding] = []

    def _add(self, sev: Severity, title: str, message: str, line: int, rec: str) -> None:
        self.findings.append(
            Finding(
                rule_id="MAINT-006",
                pillar="maintainability",
                severity=sev,
                title=title,
                message=message,
                file_path=self.rel_path,
                line_start=line,
                line_end=line,
                recommendation=rec,
            )
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "google.generativeai" or alias.name.startswith("google.generativeai."):
                self._add(
                    Severity.HIGH,
                    "SDK deprecado 'google.generativeai'",
                    f"Importación del SDK retirado `{alias.name}` en '{self.rel_path}:{node.lineno}'.",
                    node.lineno,
                    "Migra al SDK oficial actual `google-genai` (`from google import genai`).",
                )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod_name = node.module or ""
        if mod_name == "typing":
            legacy = [alias.name for alias in node.names if alias.name in _LEGACY_TYPING_NAMES]
            if legacy:
                joined = ", ".join(legacy)
                self._add(
                    Severity.LOW,
                    "Tipado legacy `typing` en Python moderno (PEP 585/604)",
                    f"`from typing import {joined}` en '{self.rel_path}:{node.lineno}' es reemplazable por sintaxis nativa.",
                    node.lineno,
                    "Usa `list[...]`, `dict[...]` y uniones `X | None` / `X | Y`.",
                )
        is_legacy_genai = mod_name.startswith("google.generativeai") or (
            mod_name == "google" and any(alias.name == "generativeai" for alias in node.names)
        )
        if is_legacy_genai:
            self._add(
                Severity.HIGH,
                "SDK deprecado 'google.generativeai'",
                f"Importación del SDK retirado `{mod_name}` en '{self.rel_path}:{node.lineno}'.",
                node.lineno,
                "Migra al SDK oficial actual `google-genai` (`from google import genai`).",
            )

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in ("utcnow", "utcfromtimestamp"):
                self._add(
                    Severity.MEDIUM,
                    "Uso de `datetime.utcnow()` deprecado en Python 3.12+",
                    f"Llamada `.{attr}()` en '{self.rel_path}:{node.lineno}' produce datetimes naive deprecados.",
                    node.lineno,
                    "Usa `datetime.now(timezone.utc)` o `datetime.fromtimestamp(ts, tz=timezone.utc)`.",
                )
            elif attr in ("parse_obj", "from_orm"):
                self._add(
                    Severity.MEDIUM,
                    "API de Pydantic v1 deprecada (`parse_obj`/`from_orm`)",
                    f"Llamada `.{attr}()` en '{self.rel_path}:{node.lineno}' obsoleta en Pydantic v2.",
                    node.lineno,
                    "Sustituye por `.model_validate(...)` (con `from_attributes=True` si aplica).",
                )
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for dec in node.decorator_list:
            if hit := _decorator_finding(dec, self.rel_path):
                self.findings.append(hit)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)  # type: ignore[arg-type]


def _scan_jsts_modern_idioms(mod: ParsedModule) -> list[Finding]:
    """Detect legacy JS/TS idioms (`var` declarations and `JSON.parse(JSON.stringify(...))`)."""
    findings: list[Finding] = []
    for idx, line in enumerate(mod.file.lines, start=1):
        stripped = line.strip()
        if _JS_VAR_RE.match(stripped):
            findings.append(
                Finding(
                    rule_id="MAINT-006",
                    pillar="maintainability",
                    severity=Severity.LOW,
                    title="Declaración legacy `var` en JS/TS",
                    message=f"Uso de `var` con scope de función en '{mod.rel_path}:{idx}'.",
                    file_path=mod.rel_path,
                    line_start=idx,
                    line_end=idx,
                    recommendation="Sustituye `var` por `const` (preferido) o `let`.",
                )
            )
        if "JSON.parse(JSON.stringify(" in stripped:
            findings.append(
                Finding(
                    rule_id="MAINT-006",
                    pillar="maintainability",
                    severity=Severity.LOW,
                    title="Clonado profundo obsoleto `JSON.parse(JSON.stringify(...))`",
                    message=f"Clonado serializado manual en '{mod.rel_path}:{idx}'.",
                    file_path=mod.rel_path,
                    line_start=idx,
                    line_end=idx,
                    recommendation="Usa la API nativa `structuredClone(obj)`.",
                )
            )
    return findings


def evaluate_modern_idioms(context: ProjectContext) -> list[Finding]:
    """Evaluate `MAINT-006` modern language idioms and SDK deprecations across source modules."""
    findings: list[Finding] = []
    for mod in context.source_modules:
        if mod.language == "python":
            try:
                tree = ast.parse(mod.file.content, filename=mod.rel_path)
            except SyntaxError:
                continue
            visitor = _PythonModernIdiomsVisitor(mod.rel_path)
            visitor.visit(tree)
            findings.extend(visitor.findings)
        elif mod.language in ("javascript", "typescript"):
            findings.extend(_scan_jsts_modern_idioms(mod))
    return findings
