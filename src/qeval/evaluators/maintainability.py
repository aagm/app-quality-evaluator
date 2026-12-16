"""Evaluator for Pillar 1: Maintainability (`MAINT-001` through `MAINT-004`)."""

from __future__ import annotations

import math

from qeval.evaluators.base import BaseEvaluator, clamp_metric_score
from qeval.evaluators.agent_rules import evaluate_agent_maintainability_rules
from qeval.evaluators.modern_idioms import evaluate_modern_idioms
from qeval.models import Finding, MetricValue, PillarRawResult, Severity
from qeval.parsers.base import ParsedFunction, ParsedModule, ProjectContext

CLONE_WINDOW_SIZE = 6
MIN_BLOCK_REPORT_LINES = 10


def compute_maintainability_index(mod: ParsedModule) -> float:
    """Compute normalized `[0, 100]` Maintainability Index for a module."""
    fn_count = len(mod.functions)
    if fn_count > 0:
        avg_fn_sloc = sum(fn.sloc for fn in mod.functions) / fn_count
        eff_sloc = max(1.0, avg_fn_sloc + 0.05 * mod.sloc)
        eff_cc = sum(fn.cyclomatic for fn in mod.functions) / fn_count
        eff_volume = max(1.0, mod.halstead_volume / fn_count)
    else:
        eff_sloc = max(1.0, float(mod.sloc))
        eff_cc = 1.0
        eff_volume = max(1.0, mod.halstead_volume)

    per_cm = min(1.0, mod.comment_lines / max(1, mod.loc))
    mi_raw = (
        171.0
        - 5.2 * math.log(eff_volume)
        - 0.23 * eff_cc
        - 16.2 * math.log(eff_sloc)
        + 50.0 * math.sin(math.sqrt(2.4 * per_cm))
    )
    return max(0.0, min(100.0, mi_raw))


def _index_clone_windows(
    modules: list[ParsedModule],
    use_structural: bool = False,
) -> dict[tuple[str, ...], list[tuple[str, int, int]]]:
    """Index all 6-line normalized (Type 1) or structural (Type 2) windows across modules."""
    window_index: dict[tuple[str, ...], list[tuple[str, int, int]]] = {}
    for mod in modules:
        norm = mod.structural_lines if use_structural else mod.normalized_lines
        for idx in range(max(0, len(norm) - CLONE_WINDOW_SIZE + 1)):
            window = norm[idx : idx + CLONE_WINDOW_SIZE]
            key = tuple(item[1] for item in window)
            if len(set(key)) >= 3:
                window_index.setdefault(key, []).append((mod.rel_path, window[0][0], window[-1][0]))
    return window_index


def _collect_clone_occurrences(
    modules: list[ParsedModule],
) -> tuple[dict[str, set[int]], list[tuple[str, int, int, str, int]], dict[str, set[int]]]:
    """Detect Type-1 exact and Type-2 renamed-variable clones across source modules."""
    dup_by_file: dict[str, set[int]] = {}
    type2_by_file: dict[str, set[int]] = {}
    clone_blocks: list[tuple[str, int, int, str, int]] = []
    seen_pairs: set[tuple[str, int, str, int]] = set()

    for use_structural in (False, True):
        target_map = type2_by_file if use_structural else dup_by_file
        for positions in _index_clone_windows(modules, use_structural=use_structural).values():
            if len(positions) < 2:
                continue
            first_file, first_start, first_end = positions[0]
            non_overlapping = [
                pos
                for pos in positions[1:]
                if pos[0] != first_file or abs(pos[1] - first_start) >= CLONE_WINDOW_SIZE
            ]
            if not non_overlapping:
                continue
            target_map.setdefault(first_file, set()).update(range(first_start, first_end + 1))
            for other_file, other_start, other_end in non_overlapping:
                target_map.setdefault(other_file, set()).update(range(other_start, other_end + 1))
                pair_key = (other_file, other_start, first_file, first_start)
                if pair_key not in seen_pairs:
                    seen_pairs.add(pair_key)
                    clone_blocks.append((other_file, other_start, other_end, first_file, first_start))

    for file_path, lines in type2_by_file.items():
        dup_by_file.setdefault(file_path, set()).update(lines)
    return dup_by_file, clone_blocks, type2_by_file


def _merge_duplicated_ranges(lines: set[int]) -> list[tuple[int, int]]:
    """Merge sorted line numbers into contiguous `[start, end]` spans."""
    if not lines:
        return []
    ordered = sorted(lines)
    spans: list[tuple[int, int]] = []
    start = prev = ordered[0]
    for line_no in ordered[1:]:
        if line_no <= prev + 2:
            prev = line_no
        else:
            spans.append((start, prev))
            start = prev = line_no
    spans.append((start, prev))
    return spans


def _module_typing_counts(mod: ParsedModule) -> tuple[int, int, int, int]:
    """Count `(filled_type_slots, total_type_slots, documented_public, total_public)` in one module."""
    filled_types = total_types = doc_public = total_public = 0
    if mod.language == "python":
        total_public += 1
        doc_public += int(mod.has_module_docstring)

    for cls in mod.classes:
        if cls.is_public:
            total_public += 1
            doc_public += int(cls.has_docstring)

    for fn in mod.functions:
        if fn.is_nested:
            continue
        if mod.language in ("python", "typescript"):
            total_types += fn.total_params + 1
            filled_types += fn.typed_params + int(fn.has_return_annotation)
        if fn.is_public and not (fn.name.startswith("__") and fn.name.endswith("__")):
            total_public += 1
            doc_public += int(fn.has_docstring)

    if mod.language == "typescript":
        filled_types = max(0, filled_types - mod.any_type_count)
    return filled_types, total_types, doc_public, total_public


def _compute_typing_and_docs(modules: list[ParsedModule]) -> tuple[float, float, list[Finding]]:
    """Compute typing coverage %, public docstring %, and `MAINT-004` findings."""
    findings: list[Finding] = []
    totals = [0, 0, 0, 0]

    for mod in modules:
        counts = _module_typing_counts(mod)
        for idx, val in enumerate(counts):
            totals[idx] += val
        if mod.language == "typescript" and mod.any_type_count > 0:
            findings.append(
                Finding(
                    rule_id="MAINT-004",
                    pillar="maintainability",
                    severity=Severity.LOW,
                    title="Uso explícito de tipo `any` en TypeScript",
                    message=f"Se detectaron {mod.any_type_count} usos de `any` en '{mod.rel_path}'.",
                    file_path=mod.rel_path,
                    line_start=1,
                    line_end=max(1, mod.loc),
                    measured_value=mod.any_type_count,
                    threshold=0,
                    recommendation="Sustituye `any` por tipos explícitos, `unknown` o genéricos acotados.",
                )
            )

    typing_pct = (totals[0] / totals[1]) * 100.0 if totals[1] > 0 else 100.0
    docs_pct = (totals[2] / totals[3]) * 100.0 if totals[3] > 0 else 100.0
    return typing_pct, docs_pct, findings


def _check_function_size(mod: ParsedModule, fn: ParsedFunction, max_fn: int, crit_fn: int) -> Finding | None:
    """Create a `MAINT-002` finding if a function exceeds its SLOC threshold."""
    if fn.sloc <= max_fn:
        return None
    sev = Severity.HIGH if fn.sloc > crit_fn else Severity.MEDIUM
    return Finding(
        rule_id="MAINT-002",
        pillar="maintainability",
        severity=sev,
        title="Función demasiado extensa (Long Function)",
        message=f"La función '{fn.qualname}' mide {fn.sloc} líneas (límite: {max_fn}).",
        file_path=mod.rel_path,
        line_start=fn.line_start,
        line_end=fn.line_end,
        measured_value=fn.sloc,
        threshold=max_fn,
        recommendation="Descompón la función en pasos auxiliares con nombres descriptivos.",
    )


def _evaluate_dead_code(context: ProjectContext) -> list[Finding]:
    """Detect private symbols (`_name`) never referenced in source or test modules (`MAINT-005`)."""
    referenced: set[str] = set()
    for mod in context.source_modules + context.test_modules:
        referenced.update(mod.referenced_symbols)

    findings: list[Finding] = []
    for mod in context.source_modules:
        for sym_name, line_no in mod.defined_private_symbols:
            if sym_name not in referenced:
                findings.append(
                    Finding(
                        rule_id="MAINT-005",
                        pillar="maintainability",
                        severity=Severity.LOW,
                        title="Posible código muerto (símbolo privado sin referencias)",
                        message=f"El símbolo privado '{sym_name}' en '{mod.rel_path}:{line_no}' no tiene referencias en el proyecto.",
                        file_path=mod.rel_path,
                        line_start=line_no,
                        line_end=line_no,
                        recommendation="Elimina la definición obsoleta o añádele pruebas si sigue siendo necesaria.",
                    )
                )
    return findings


class MaintainabilityEvaluator(BaseEvaluator):
    """Evaluates MI, God Files, Long Functions, DRY duplication, dead code, typing, and docstrings."""

    pillar = "maintainability"

    def evaluate(self, context: ProjectContext) -> PillarRawResult:
        """Compute maintainability metrics and actionable findings."""
        modules = context.source_modules
        thresholds = context.config.maintainability
        if not modules:
            return PillarRawResult(
                pillar=self.pillar,
                metrics=[MetricValue("MAINT-001", "Maintainability Index", 100.0, "index", "PASS")],
                metric_scores=[100.0],
            )

        project_mi, findings = self._evaluate_mi_and_sizes(modules, thresholds)
        dup_pct, dup_findings = self._evaluate_duplication(modules, thresholds)
        typing_pct, docs_pct, maint4_findings = _compute_typing_and_docs(modules)
        findings.extend(dup_findings)
        findings.extend(maint4_findings)
        findings.extend(self._typing_doc_summary_findings(modules[0].rel_path, typing_pct, docs_pct, thresholds))
        findings.extend(_evaluate_dead_code(context))
        findings.extend(evaluate_modern_idioms(context))
        findings.extend(evaluate_agent_maintainability_rules(context))

        metrics = [
            MetricValue("MAINT-001", "Maintainability Index", round(project_mi, 2), "index", "PASS" if project_mi >= 65.0 else "WARN"),
            MetricValue("MAINT-003", "Code Duplication", round(dup_pct, 2), "%", "PASS" if dup_pct <= thresholds.max_duplication_pct else "FAIL"),
            MetricValue("MAINT-004", "Typing Coverage", round(typing_pct, 2), "%", "PASS" if typing_pct >= thresholds.min_typing_pct else "WARN"),
            MetricValue("MAINT-004-DOC", "Public Docstring Coverage", round(docs_pct, 2), "%", "PASS" if docs_pct >= thresholds.min_docstring_pct else "WARN"),
        ]
        metric_scores = [
            clamp_metric_score(project_mi, optimal=80.0, critical=30.0),
            clamp_metric_score(dup_pct, optimal=2.0, critical=20.0),
            clamp_metric_score(typing_pct, optimal=85.0, critical=20.0),
            clamp_metric_score(docs_pct, optimal=70.0, critical=10.0),
        ]
        return PillarRawResult(pillar=self.pillar, metrics=metrics, findings=self.filter_findings(findings, context), metric_scores=metric_scores)

    def _typing_doc_summary_findings(
        self,
        sample_path: str,
        typing_pct: float,
        docs_pct: float,
        thresholds: object,
    ) -> list[Finding]:
        """Emit project-wide typing/docstring alerts when coverage falls below minimum."""
        findings: list[Finding] = []
        min_typing = getattr(thresholds, "min_typing_pct", 80.0)
        min_docs = getattr(thresholds, "min_docstring_pct", 60.0)
        if typing_pct < 60.0:
            sev = Severity.MEDIUM if typing_pct < 30.0 else Severity.LOW
            findings.append(
                Finding(
                    rule_id="MAINT-004",
                    pillar=self.pillar,
                    severity=sev,
                    title="Cobertura baja de anotaciones de tipo",
                    message=f"La cobertura de tipado del proyecto es {typing_pct:.1f}% (objetivo >= {min_typing:.0f}%).",
                    file_path=sample_path,
                    line_start=1,
                    line_end=1,
                    measured_value=round(typing_pct, 1),
                    threshold=min_typing,
                    recommendation="Añade type hints en parámetros y retornos de funciones públicas.",
                )
            )
        if docs_pct < 40.0:
            findings.append(
                Finding(
                    rule_id="MAINT-004",
                    pillar=self.pillar,
                    severity=Severity.LOW,
                    title="Documentación pública insuficiente",
                    message=f"Solo el {docs_pct:.1f}% de los símbolos públicos tienen docstring/JSDoc.",
                    file_path=sample_path,
                    line_start=1,
                    line_end=1,
                    measured_value=round(docs_pct, 1),
                    threshold=min_docs,
                    recommendation="Documenta módulos, clases y funciones públicas con docstrings concisos.",
                )
            )
        return findings

    def _evaluate_mi_and_sizes(self, modules: list[ParsedModule], thresholds: object) -> tuple[float, list[Finding]]:
        """Evaluate `MAINT-001` (MI) and `MAINT-002` (file and function size limits)."""
        findings: list[Finding] = []
        weighted_mi_sum = 0.0
        total_sloc = 0
        max_file = getattr(thresholds, "max_file_sloc", 400)
        crit_file = getattr(thresholds, "critical_file_sloc", 800)
        max_fn = getattr(thresholds, "max_function_sloc", 50)
        crit_fn = getattr(thresholds, "critical_function_sloc", 100)

        for mod in modules:
            mi = compute_maintainability_index(mod)
            weight = max(1, mod.sloc)
            weighted_mi_sum += mi * weight
            total_sloc += weight
            if mod.sloc >= 15 and mi < 65.0:
                findings.append(
                    Finding(
                        rule_id="MAINT-001", pillar=self.pillar, severity=Severity.HIGH if mi < 40.0 else Severity.MEDIUM,
                        title="Índice de Mantenibilidad reducido", message=f"El archivo '{mod.rel_path}' tiene un MI de {mi:.1f} (< 65.0).",
                        file_path=mod.rel_path, line_start=1, line_end=max(1, mod.loc), measured_value=round(mi, 1), threshold=65.0,
                        recommendation="Divide el archivo y simplifica funciones con alta densidad lógica.",
                    )
                )
            if mod.sloc > max_file:
                findings.append(
                    Finding(
                        rule_id="MAINT-002", pillar=self.pillar, severity=Severity.HIGH if mod.sloc > crit_file else Severity.MEDIUM,
                        title="Archivo monolítico (God File)", message=f"'{mod.rel_path}' tiene {mod.sloc} SLOC (límite: {max_file}).",
                        file_path=mod.rel_path, line_start=1, line_end=max(1, mod.loc), measured_value=mod.sloc, threshold=max_file,
                        recommendation="Separa responsabilidades en módulos más pequeños y cohesivos.",
                    )
                )
            findings.extend(f for f in (_check_function_size(mod, fn, max_fn, crit_fn) for fn in mod.functions) if f is not None)

        return weighted_mi_sum / max(1, total_sloc), findings

    def _build_clone_span_finding(
        self,
        file_path: str,
        span_start: int,
        span_end: int,
        clone_blocks: list[tuple[str, int, int, str, int]],
        is_t2: bool,
    ) -> Finding:
        """Build a `MAINT-003` finding for one merged duplicated span."""
        kind = "estructural Tipo 2" if is_t2 else "exacto"
        match_hint = "otro módulo"
        for blk in clone_blocks:
            if blk[0] == file_path and abs(blk[1] - span_start) <= 6:
                match_hint = f"{blk[3]}:{blk[4]}"
                break
        return Finding(
            rule_id="MAINT-003", pillar=self.pillar, severity=Severity.MEDIUM,
            title=f"Bloque de código duplicado ({kind}, Violación DRY)",
            message=f"Bloque {kind} de ~{span_end - span_start + 1} líneas en '{file_path}:{span_start}-{span_end}' (similar a {match_hint}).",
            file_path=file_path, line_start=span_start, line_end=span_end,
            measured_value=span_end - span_start + 1, threshold=MIN_BLOCK_REPORT_LINES,
            recommendation="Extrae el bloque repetido a un helper o función compartida.",
        )

    def _evaluate_duplication(self, modules: list[ParsedModule], thresholds: object) -> tuple[float, list[Finding]]:
        """Evaluate `MAINT-003` DRY duplication percentage and report large clone blocks."""
        total_sloc = sum(mod.sloc for mod in modules)
        dup_by_file, clone_blocks, type2_by_file = _collect_clone_occurrences(modules)
        dup_pct = (sum(len(lines) for lines in dup_by_file.values()) / max(1, total_sloc)) * 100.0

        findings: list[Finding] = []
        for file_path, lines in dup_by_file.items():
            t2_lines = type2_by_file.get(file_path, set())
            for span_start, span_end in _merge_duplicated_ranges(lines):
                if (span_end - span_start + 1) < MIN_BLOCK_REPORT_LINES:
                    continue
                is_t2 = any(ln in t2_lines for ln in range(span_start, span_end + 1))
                findings.append(self._build_clone_span_finding(file_path, span_start, span_end, clone_blocks, is_t2))

        max_dup = getattr(thresholds, "max_duplication_pct", 5.0)
        crit_dup = getattr(thresholds, "critical_duplication_pct", 15.0)
        if dup_pct > max_dup and not findings:
            findings.append(
                Finding(
                    rule_id="MAINT-003", pillar=self.pillar, severity=Severity.HIGH if dup_pct > crit_dup else Severity.MEDIUM,
                    title="Porcentaje global de duplicación elevado", message=f"La duplicación de código alcanza {dup_pct:.1f}% (límite: {max_dup:.1f}%).",
                    file_path=modules[0].rel_path, line_start=1, line_end=1, measured_value=round(dup_pct, 1), threshold=max_dup,
                    recommendation="Refactoriza los fragmentos repetidos en abstracciones reutilizables.",
                )
            )
        return dup_pct, findings
