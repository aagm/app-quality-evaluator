"""Test pyramid classification and tier balance evaluation (`TEST-005`: unit, integration, e2e, uat_bdd)."""

from __future__ import annotations

import re

from qeval.models import Finding, MetricValue, Severity
from qeval.parsers.base import ParsedFunction, ParsedModule, ProjectContext, STRING_LITERAL_RE

_PATH_SEG_RE = re.compile(r"[/\\.\-]+")
_PATH_TOKEN_RE = re.compile(r"[/\\.\-_]+")

_UAT_PATH_TOKENS = frozenset({"uat", "bdd", "features", "feature", "acceptance", "user_journey"})
_UAT_CODE_MARKERS = ("pytest_bdd", "behave", "cucumber")

_E2E_PATH_TOKENS = frozenset(
    {"e2e", "end2end", "end_to_end", "cypress", "playwright", "selenium", "puppeteer", "webdriver"}
)
_E2E_CODE_MARKERS = ("playwright", "cypress", "selenium", "puppeteer", "webdriver")

_INT_PATH_TOKENS = frozenset({"integration", "edge_cases", "contract", "api_test"})
_INT_CODE_MARKERS = (
    "testcontainers",
    "testclient",
    "asyncclient",
    "supertest",
    "httpx",
    "sqlalchemy",
    "psycopg",
    "sqlite3",
    "clirunner",
)

_TIER_RULES: tuple[tuple[str, frozenset[str], tuple[str, ...]], ...] = (
    ("uat_bdd", _UAT_PATH_TOKENS, _UAT_CODE_MARKERS),
    ("e2e", _E2E_PATH_TOKENS, _E2E_CODE_MARKERS),
    ("integration", _INT_PATH_TOKENS, _INT_CODE_MARKERS),
)


def _module_signals(mod: ParsedModule) -> tuple[set[str], str]:
    """Extract normalized path tokens and non-string code/import tokens for a test module."""
    lower_path = mod.rel_path.lower()
    path_tokens = set(_PATH_SEG_RE.split(lower_path)) | set(_PATH_TOKEN_RE.split(lower_path))
    imports_blob = " ".join(edge.raw_import.lower() for edge in mod.imports)
    if mod.language == "python":
        syms_blob = " ".join(sym.lower() for sym in mod.referenced_symbols)
        return path_tokens, f"{imports_blob} {syms_blob}"
    stripped_body = STRING_LITERAL_RE.sub("", mod.file.content).lower()
    return path_tokens, f"{imports_blob} {stripped_body}"


def classify_test_module(mod: ParsedModule) -> str:
    """Classify a test module into `uat_bdd`, `e2e`, `integration`, or `unit`."""
    if mod.language == "gherkin":
        mod.test_kind = "uat_bdd"
        return "uat_bdd"
    path_tokens, code_blob = _module_signals(mod)
    for kind, tok_set, markers in _TIER_RULES:
        if (path_tokens & tok_set) or any(m in code_blob for m in markers):
            mod.test_kind = kind
            return kind
    mod.test_kind = "unit"
    return "unit"


def _check_overmocked_tier(mod: ParsedModule, fn: ParsedFunction) -> Finding | None:
    """Flag excessive mocking in E2E, UAT/BDD, or integration tests (`TEST-005`)."""
    limit = 2 if mod.test_kind in ("e2e", "uat_bdd") else 4 if mod.test_kind == "integration" else None
    if limit is None or fn.mock_count < limit:
        return None
    return Finding(
        rule_id="TEST-005",
        pillar="tests",
        severity=Severity.MEDIUM,
        title=f"Test {mod.test_kind.upper()} desvirtuado por exceso de mocks",
        message=(
            f"El test '{fn.qualname}' ({mod.test_kind}) usa {fn.mock_count} mocks "
            f"(límite para {mod.test_kind}: < {limit})."
        ),
        file_path=mod.rel_path,
        line_start=fn.line_start,
        line_end=fn.line_end,
        measured_value=fn.mock_count,
        threshold=limit - 1,
        recommendation="En tests de integración/E2E verifica colaboradores reales o entornos efímeros sin mocks.",
    )


def _evaluate_pyramid_balance(
    counts: dict[str, int],
    context: ProjectContext,
    sample_path: str,
) -> list[Finding]:
    """Emit `TEST-005` findings for inverted pyramids or pure-unit applications."""
    total = sum(counts.values())
    unit_pct = (counts["unit"] / total) * 100.0
    findings: list[Finding] = []
    if total >= 3 and unit_pct < 30.0:
        findings.append(
            Finding(
                rule_id="TEST-005",
                pillar="tests",
                severity=Severity.MEDIUM,
                title="Pirámide de testing invertida (Ice-Cream Cone)",
                message=(
                    f"Solo el {unit_pct:.1f}% ({counts['unit']}/{total}) de los tests son unitarios "
                    f"(integración={counts['integration']}, e2e={counts['e2e']}, uat_bdd={counts['uat_bdd']})."
                ),
                file_path=sample_path,
                line_start=1,
                line_end=1,
                measured_value=round(unit_pct, 1),
                threshold=30.0,
                recommendation="Refuerza la base con tests unitarios rápidos (>= 30% de la suite).",
            )
        )
    source_sloc = sum(m.sloc for m in context.source_modules)
    upper_tiers = counts["integration"] + counts["e2e"] + counts["uat_bdd"]
    if context.config.project_type == "application" and source_sloc >= 500 and total >= 5 and upper_tiers == 0:
        findings.append(
            Finding(
                rule_id="TEST-005",
                pillar="tests",
                severity=Severity.LOW,
                title="Ausencia de tests de integración, E2E o UAT/BDD",
                message=f"Los {total} tests detectados son únicamente unitarios; no se verifican flujos integrados.",
                file_path=sample_path,
                line_start=1,
                line_end=1,
                measured_value=0,
                threshold=1,
                recommendation="Añade pruebas de integración/API y flujos E2E o escenarios BDD críticos.",
            )
        )
    return findings


def evaluate_test_pyramid(context: ProjectContext) -> tuple[list[MetricValue], list[Finding]]:
    """Classify test tiers (`unit`, `integration`, `e2e`, `uat_bdd`) and detect pyramid imbalances."""
    counts = {"unit": 0, "integration": 0, "e2e": 0, "uat_bdd": 0}
    findings: list[Finding] = []

    for mod in context.test_modules:
        kind = classify_test_module(mod)
        for fn in mod.functions:
            if not fn.is_test or fn.is_skipped:
                continue
            counts[kind] += 1
            if hit := _check_overmocked_tier(mod, fn):
                findings.append(hit)

    total = sum(counts.values())
    if total == 0:
        return [], []

    unit_pct = (counts["unit"] / total) * 100.0
    upper_count = counts["e2e"] + counts["uat_bdd"]
    metrics = [
        MetricValue("TEST-005-UNIT", "Unit Tests Share", round(unit_pct, 1), "%", "PASS" if unit_pct >= 30.0 else "WARN"),
        MetricValue("TEST-005-INT", "Integration Tests", counts["integration"], "tests", "PASS"),
        MetricValue("TEST-005-E2E", "E2E & UAT/BDD Tests", upper_count, "tests", "PASS"),
    ]
    findings.extend(_evaluate_pyramid_balance(counts, context, context.test_modules[0].rel_path))
    return metrics, findings
