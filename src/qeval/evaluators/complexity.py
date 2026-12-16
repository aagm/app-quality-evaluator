"""Evaluator for Pillar 2: Complexity, Architectural Coupling, and Over-Engineering."""

from __future__ import annotations

from pathlib import Path

from qeval.evaluators.architecture import (
    build_dependency_graph,
    check_layer_boundaries,
    count_production_dependencies,
    extract_shortest_cycle,
    find_tarjan_sccs,
)
from qeval.evaluators.base import BaseEvaluator, clamp_metric_score
from qeval.models import (
    DependencyGraphSummary,
    Finding,
    HubModuleInfo,
    MetricValue,
    PillarRawResult,
    Severity,
)
from qeval.parsers.base import ParsedClass, ParsedFunction, ParsedModule, ProjectContext
from qeval.scanner import ScannedFile

IGNORED_EXTERNAL_BASES = frozenset({"object", "ABC", "ABCMeta", "Protocol", "Exception", "BaseException"})


def _base_leaf_name(base: str) -> str:
    """Return the unqualified identifier of a base class or interface."""
    return base.split(".")[-1].split("[")[0].strip()


def _class_public_method_names(cls: ParsedClass) -> set[str]:
    """Return non-dunder method names defined on a class."""
    return {fn.name for fn in cls.methods if not fn.name.startswith("__")}


def _check_cyclomatic(rel_path: str, fn: ParsedFunction, thresholds: object) -> Finding | None:
    """Return a `COMP-001` finding if `fn.cyclomatic` exceeds configured threshold."""
    max_cc = getattr(thresholds, "max_cyclomatic", 10)
    if fn.cyclomatic <= max_cc:
        return None
    high_cc = getattr(thresholds, "high_cyclomatic", 20)
    crit_cc = getattr(thresholds, "critical_cyclomatic", 35)
    sev = Severity.CRITICAL if fn.cyclomatic > crit_cc else (Severity.HIGH if fn.cyclomatic > high_cc else Severity.MEDIUM)
    return Finding(
        rule_id="COMP-001",
        pillar="complexity",
        severity=sev,
        title=f"Complejidad ciclomática elevada (CC={fn.cyclomatic} > {max_cc})",
        message=f"La función '{fn.qualname}' tiene complejidad ciclomática {fn.cyclomatic}.",
        file_path=rel_path,
        line_start=fn.line_start,
        line_end=fn.line_end,
        measured_value=fn.cyclomatic,
        threshold=max_cc,
        recommendation="Divide en funciones puras por caso o usa tablas de decisión / retornos tempranos.",
    )


def _check_cognitive_and_params(rel_path: str, fn: ParsedFunction, thresholds: object) -> list[Finding]:
    """Evaluate `COMP-002` cognitive complexity, nesting depth, and parameter count."""
    findings: list[Finding] = []
    max_cog = getattr(thresholds, "max_cognitive", 15)
    max_nest = getattr(thresholds, "max_nesting_depth", 3)
    if fn.cognitive > max_cog or fn.max_nesting > max_nest:
        high_cog = getattr(thresholds, "high_cognitive", 25)
        high_nest = getattr(thresholds, "high_nesting_depth", 5)
        sev = Severity.HIGH if (fn.cognitive > high_cog or fn.max_nesting > high_nest) else Severity.MEDIUM
        findings.append(
            Finding(
                rule_id="COMP-002",
                pillar="complexity",
                severity=sev,
                title="Complejidad cognitiva o anidamiento profundo",
                message=f"'{fn.qualname}' presenta complejidad cognitiva {fn.cognitive} y anidamiento {fn.max_nesting}.",
                file_path=rel_path,
                line_start=fn.line_start,
                line_end=fn.line_end,
                measured_value=max(fn.cognitive, fn.max_nesting),
                threshold=max_cog if fn.cognitive > max_cog else max_nest,
                recommendation="Aplica guard clauses (retornos tempranos) y extrae bucles internos.",
            )
        )
    max_params = getattr(thresholds, "max_params", 5)
    if fn.param_count > max_params:
        high_params = getattr(thresholds, "high_params", 7)
        findings.append(
            Finding(
                rule_id="COMP-002",
                pillar="complexity",
                severity=Severity.MEDIUM if fn.param_count > high_params else Severity.LOW,
                title="Exceso de parámetros en firma de función",
                message=f"'{fn.qualname}' recibe {fn.param_count} parámetros (límite: {max_params}).",
                file_path=rel_path,
                line_start=fn.line_start,
                line_end=fn.line_start,
                measured_value=fn.param_count,
                threshold=max_params,
                recommendation="Agrupa parámetros cohesivos en un dataclass o objeto de configuración.",
            )
        )
    return findings


def _count_abstraction_implementations(
    abs_cls: ParsedClass,
    concrete_classes: list[ParsedClass],
) -> tuple[int, list[ParsedClass]]:
    """Count explicit (and structural Protocol) implementations of an abstract class."""
    explicit = [c for c in concrete_classes if any(_base_leaf_name(b) == abs_cls.name for b in c.bases)]
    if explicit or not abs_cls.is_protocol:
        return len(explicit), explicit
    proto_methods = _class_public_method_names(abs_cls)
    if not proto_methods:
        return 0, []
    structural = [c for c in concrete_classes if proto_methods.issubset(_class_public_method_names(c))]
    return len(structural), structural


def _compute_dit(name: str, class_bases: dict[str, list[str]], cache: dict[str, int], visiting: set[str]) -> int:
    """Compute Depth of Inheritance Tree (DIT) for a class within project boundaries."""
    if name in cache:
        return cache[name]
    if name in visiting or name not in class_bases:
        return 0
    visiting.add(name)
    internal_parents = [b for b in class_bases[name] if b in class_bases and b not in IGNORED_EXTERNAL_BASES]
    parent_depth = max((_compute_dit(p, class_bases, cache, visiting) for p in internal_parents), default=0)
    visiting.remove(name)
    cache[name] = 1 + parent_depth
    return cache[name]


class ComplexityArchitectureEvaluator(BaseEvaluator):
    """Evaluates local complexity (`COMP-*`), coupling/cycles (`ARCH-*`), and over-engineering (`OVER-*`)."""

    pillar = "complexity"

    def evaluate(self, context: ProjectContext) -> PillarRawResult:
        """Compute complexity, architectural graph, and over-engineering metrics and findings."""
        modules = context.source_modules
        thresholds = context.config.complexity
        if not modules:
            return PillarRawResult(
                pillar=self.pillar,
                metrics=[MetricValue("COMP-001", "Avg Cyclomatic Complexity", 1.0, "paths", "PASS")],
                metric_scores=[100.0],
                dependency_graph=DependencyGraphSummary(),
            )

        avg_cc, max_cc, findings = self._evaluate_function_complexity(modules, thresholds)
        graph_summary, arch_findings, cycle_ratio = self._evaluate_architecture(
            modules,
            thresholds,
            context.config.forbidden_imports,
        )
        findings.extend(arch_findings)
        findings.extend(self._evaluate_class_cohesion(modules, thresholds))
        if context.config.project_type == "application":
            findings.extend(self._evaluate_orphan_abstractions(modules))
        findings.extend(self._evaluate_passthrough_and_inheritance(modules, thresholds))
        findings.extend(self._evaluate_fragmentation_and_deps(modules, context.config_files, thresholds))

        metrics = [
            MetricValue("COMP-001", "Max Cyclomatic Complexity", max_cc, "paths", "PASS" if max_cc <= thresholds.max_cyclomatic else "FAIL"),
            MetricValue("COMP-001-AVG", "Avg Cyclomatic Complexity", round(avg_cc, 2), "paths", "PASS" if avg_cc <= thresholds.max_cyclomatic else "WARN"),
            MetricValue("ARCH-002", "Circular Dependency Cycles", len(graph_summary.circular_cycles), "cycles", "PASS" if not graph_summary.circular_cycles else "FAIL"),
            MetricValue("ARCH-001", "Hub / God Modules", len(graph_summary.hub_modules), "modules", "PASS" if not graph_summary.hub_modules else "FAIL"),
        ]
        metric_scores = [
            clamp_metric_score(avg_cc, optimal=2.5, critical=15.0),
            clamp_metric_score(float(max_cc), optimal=8.0, critical=30.0),
            clamp_metric_score(cycle_ratio * 100.0, optimal=0.0, critical=30.0),
        ]
        return PillarRawResult(
            pillar=self.pillar,
            metrics=metrics,
            findings=self.filter_findings(findings, context),
            metric_scores=metric_scores,
            dependency_graph=graph_summary,
        )

    def _evaluate_function_complexity(self, modules: list[ParsedModule], thresholds: object) -> tuple[float, int, list[Finding]]:
        """Evaluate `COMP-001` and `COMP-002` across all source functions."""
        findings: list[Finding] = []
        cc_values: list[int] = []
        for mod in modules:
            for fn in mod.functions:
                cc_values.append(fn.cyclomatic)
                cyc_finding = _check_cyclomatic(mod.rel_path, fn, thresholds)
                if cyc_finding is not None:
                    findings.append(cyc_finding)
                findings.extend(_check_cognitive_and_params(mod.rel_path, fn, thresholds))
        avg_cc = (sum(cc_values) / len(cc_values)) if cc_values else 1.0
        return avg_cc, (max(cc_values) if cc_values else 1), findings

    def _evaluate_architecture(
        self,
        modules: list[ParsedModule],
        thresholds: object,
        forbidden_imports: list[dict[str, str]] | None = None,
    ) -> tuple[DependencyGraphSummary, list[Finding], float]:
        """Evaluate `ARCH-001` (coupling & hubs), `ARCH-002` (cycles), and `ARCH-003` (layers)."""
        adj, ca, ce, instability, total_edges = build_dependency_graph(modules)
        total_modules = len(modules)
        hub_ce = getattr(thresholds, "max_afferent_efferent_hub", 12)
        min_ca = getattr(thresholds, "min_hub_ca", 5)
        ce_limit = min(hub_ce, max(10, int(0.35 * total_modules))) if total_modules >= 8 else hub_ce

        hub_modules: list[HubModuleInfo] = []
        findings: list[Finding] = []
        for mod_path in sorted(adj):
            mod_ca, mod_ce, mod_i = ca[mod_path], ce[mod_path], round(instability[mod_path], 2)
            if mod_ce > ce_limit and mod_ca >= min_ca:
                hub_modules.append(HubModuleInfo(module=mod_path, ca=mod_ca, ce=mod_ce, instability=mod_i))
                findings.append(
                    Finding(
                        rule_id="ARCH-001",
                        pillar=self.pillar,
                        severity=Severity.HIGH,
                        title="Módulo Hub / God Module detectado",
                        message=f"'{mod_path}' concentra Ca={mod_ca} y Ce={mod_ce} (inestabilidad I={mod_i:.2f}).",
                        file_path=mod_path,
                        line_start=1,
                        line_end=1,
                        measured_value=mod_ce,
                        threshold=ce_limit,
                        recommendation="Divide el módulo por dominio funcional y reduce dependencias salientes.",
                    )
                )
            if mod_i < 0.2 and mod_ca >= 5:
                findings.extend(self._check_sdp_edges(mod_path, mod_ca, mod_i, adj[mod_path], instability))

        circular_cycles, cycle_findings, cycle_ratio = self._evaluate_cycles(adj, total_modules)
        findings.extend(cycle_findings)
        findings.extend(check_layer_boundaries(adj, list(forbidden_imports or [])))
        summary = DependencyGraphSummary(total_modules=total_modules, total_edges=total_edges, circular_cycles=circular_cycles, hub_modules=hub_modules)
        return summary, findings, cycle_ratio

    def _evaluate_class_cohesion(self, modules: list[ParsedModule], thresholds: object) -> list[Finding]:
        """Evaluate `COMP-003` class cohesion (LCOM4) on classes with >=6 methods and >=4 attributes."""
        max_lcom = getattr(thresholds, "max_lcom", 1)
        findings: list[Finding] = []
        for mod in modules:
            for cls in mod.classes:
                non_dunder = [m for m in cls.methods if not m.name.startswith("__") and not m.is_nested]
                if len(non_dunder) >= 6 and cls.instance_attrs_count >= 4 and cls.lcom4 > max_lcom:
                    findings.append(
                        Finding(
                            rule_id="COMP-003",
                            pillar=self.pillar,
                            severity=Severity.HIGH if cls.lcom4 >= 3 else Severity.MEDIUM,
                            title="Baja cohesión de clase (God Class / LCOM4 elevado)",
                            message=(
                                f"La clase '{cls.name}' presenta LCOM4={cls.lcom4} "
                                f"({len(non_dunder)} métodos y {cls.instance_attrs_count} atributos en componentes inconexas)."
                            ),
                            file_path=mod.rel_path,
                            line_start=cls.line_start,
                            line_end=cls.line_end,
                            measured_value=cls.lcom4,
                            threshold=max_lcom,
                            recommendation="Divide la clase por grupos cohesivos de atributos y métodos.",
                        )
                    )
        return findings

    def _check_sdp_edges(self, mod_path: str, mod_ca: int, mod_i: float, targets: set[str], instability: dict[str, float]) -> list[Finding]:
        """Flag Stable Dependencies Principle violations."""
        return [
            Finding(
                rule_id="ARCH-001",
                pillar=self.pillar,
                severity=Severity.MEDIUM,
                title="Violación del Principio de Dependencias Estables (SDP)",
                message=f"'{mod_path}' (I={mod_i:.2f}, Ca={mod_ca}) depende de '{dep}' (I={instability[dep]:.2f}).",
                file_path=mod_path,
                line_start=1,
                line_end=1,
                measured_value=round(instability[dep], 2),
                threshold=0.8,
                recommendation="Invierte la dependencia mediante una interfaz estable o eventos.",
            )
            for dep in sorted(targets)
            if instability.get(dep, 0.0) > 0.8
        ]

    def _evaluate_cycles(self, adj: dict[str, set[str]], total_modules: int) -> tuple[list[list[str]], list[Finding], float]:
        """Run Tarjan SCC and build `ARCH-002` cycle findings."""
        sccs = find_tarjan_sccs(adj)
        circular_cycles: list[list[str]] = []
        modules_in_cycles: set[str] = set()
        findings: list[Finding] = []
        for scc in sccs:
            modules_in_cycles.update(scc)
            cycle = extract_shortest_cycle(scc, adj)
            circular_cycles.append(cycle)
            findings.append(
                Finding(
                    rule_id="ARCH-002",
                    pillar=self.pillar,
                    severity=Severity.HIGH,
                    title=f"Dependencia circular detectada ({len(cycle)} módulos)",
                    message=f"Ciclo de importación: {' -> '.join(cycle + [cycle[0]])}",
                    file_path=cycle[0],
                    line_start=1,
                    line_end=1,
                    measured_value=len(cycle),
                    threshold=0,
                    recommendation="Extrae los tipos o interfaces compartidas a un módulo común de nivel inferior.",
                )
            )
        return circular_cycles, findings, len(modules_in_cycles) / max(1, total_modules)

    def _evaluate_orphan_abstractions(self, modules: list[ParsedModule]) -> list[Finding]:
        """Evaluate `OVER-001` speculative abstractions (0 or 1 concrete implementations)."""
        abstract_defs: list[tuple[str, ParsedClass]] = []
        concrete_classes: list[ParsedClass] = []
        for mod in modules:
            for cls in mod.classes:
                target_list = abstract_defs if (cls.is_abstract or cls.is_interface) else None
                if target_list is not None:
                    target_list.append((mod.rel_path, cls))
                else:
                    concrete_classes.append(cls)

        findings: list[Finding] = []
        for file_path, abs_cls in abstract_defs:
            impl_count, impls = _count_abstraction_implementations(abs_cls, concrete_classes)
            if impl_count <= 1:
                findings.append(_build_orphan_finding(file_path, abs_cls, impl_count, impls))
        return findings

    def _evaluate_passthrough_and_inheritance(self, modules: list[ParsedModule], thresholds: object) -> list[Finding]:
        """Evaluate `OVER-002` pass-through wrappers and deep inheritance hierarchies."""
        class_bases = _collect_class_bases(modules)
        depth_cache: dict[str, int] = {}
        max_dit = getattr(thresholds, "max_inheritance_depth", 3)
        findings: list[Finding] = []

        for mod in modules:
            for cls in mod.classes:
                if cls.is_pass_through:
                    findings.append(_build_passthrough_finding(mod.rel_path, cls))
                dit = _compute_dit(cls.name, class_bases, depth_cache, set())
                if dit > max_dit:
                    findings.append(_build_dit_finding(mod.rel_path, cls, dit, max_dit))
        return findings

    def _evaluate_fragmentation_and_deps(
        self,
        modules: list[ParsedModule],
        config_files: list[ScannedFile],
        thresholds: object,
    ) -> list[Finding]:
        """Evaluate `OVER-003` excessive micro-file fragmentation and dependency bloat."""
        findings: list[Finding] = []
        micro_finding = _check_micro_files(modules, getattr(thresholds, "max_micro_file_ratio", 0.30))
        if micro_finding is not None:
            findings.append(micro_finding)

        bloat_finding = _check_dependency_bloat(
            modules,
            config_files,
            getattr(thresholds, "max_deps_per_kloc", 15.0),
        )
        if bloat_finding is not None:
            findings.append(bloat_finding)
        return findings


def _collect_class_bases(modules: list[ParsedModule]) -> dict[str, list[str]]:
    """Build mapping from class name to base leaf names across source modules."""
    bases: dict[str, list[str]] = {}
    for mod in modules:
        for cls in mod.classes:
            bases[cls.name] = [_base_leaf_name(b) for b in cls.bases]
    return bases


def _build_orphan_finding(
    file_path: str,
    abs_cls: ParsedClass,
    impl_count: int,
    impls: list[ParsedClass],
) -> Finding:
    """Create `OVER-001` finding for an abstraction with 0 or 1 implementation."""
    impl_hint = f" ('{impls[0].name}')" if len(impls) == 1 else ""
    return Finding(
        rule_id="OVER-001",
        pillar="complexity",
        severity=Severity.MEDIUM if impl_count == 1 else Severity.LOW,
        title="Abstracción con una única implementación" if impl_count == 1 else "Abstracción huérfana sin implementaciones",
        message=f"La abstracción '{abs_cls.name}' tiene {impl_count} implementación(es) concreta(s){impl_hint}.",
        file_path=file_path,
        line_start=abs_cls.line_start,
        line_end=abs_cls.line_end,
        measured_value=impl_count,
        threshold=2,
        recommendation="Usa directamente la clase concreta hasta que exista una segunda implementación real.",
    )


def _build_passthrough_finding(rel_path: str, cls: ParsedClass) -> Finding:
    """Create `OVER-002` finding for a pass-through wrapper class."""
    return Finding(
        rule_id="OVER-002",
        pillar="complexity",
        severity=Severity.MEDIUM,
        title="Capa Pass-Through / Middle-Man detectada",
        message=f"La clase '{cls.name}' delega >= 80% de sus métodos directamente sin lógica.",
        file_path=rel_path,
        line_start=cls.line_start,
        line_end=cls.line_end,
        measured_value=len(cls.methods),
        threshold=3,
        recommendation="Elimina el wrapper intermediario e invoca directamente al colaborador.",
    )


def _build_dit_finding(rel_path: str, cls: ParsedClass, dit: int, max_dit: int) -> Finding:
    """Create `OVER-002` finding for a deep inheritance hierarchy."""
    return Finding(
        rule_id="OVER-002",
        pillar="complexity",
        severity=Severity.HIGH if dit > max_dit + 1 else Severity.MEDIUM,
        title="Árbol de herencia excesivamente profundo",
        message=f"La clase '{cls.name}' alcanza profundidad de herencia {dit} (límite: {max_dit}).",
        file_path=rel_path,
        line_start=cls.line_start,
        line_end=cls.line_end,
        measured_value=dit,
        threshold=max_dit,
        recommendation="Prefiere composición sobre herencia profunda para mantener el diseño flexible.",
    )


def _is_micro_module(mod: ParsedModule) -> bool:
    """Return True if module is a tiny boilerplate-dominated source file."""
    if mod.sloc >= 15:
        return False
    return (mod.import_only_lines / max(1, mod.sloc)) > 0.60 or mod.sloc <= 4


def _check_micro_files(modules: list[ParsedModule], max_ratio: float) -> Finding | None:
    """Detect over-fragmentation into trivial micro-files (`OVER-003`)."""
    ignored_names = ("__init__.py", "index.ts", "index.js")
    eligible = [m for m in modules if Path(m.rel_path).name not in ignored_names]
    if len(eligible) < 5:
        return None
    micro = [m for m in eligible if _is_micro_module(m)]
    ratio = len(micro) / len(eligible)
    if ratio <= max_ratio:
        return None
    return Finding(
        rule_id="OVER-003",
        pillar="complexity",
        severity=Severity.MEDIUM,
        title="Fragmentación excesiva en micro-archivos",
        message=f"{len(micro)} de {len(eligible)} módulos ({ratio:.0%}) son micro-archivos triviales.",
        file_path=micro[0].rel_path,
        line_start=1,
        line_end=1,
        measured_value=round(ratio * 100.0, 1),
        threshold=round(max_ratio * 100.0, 1),
        recommendation="Consolida archivos triviales del mismo dominio en módulos cohesivos.",
    )


def _check_dependency_bloat(
    modules: list[ParsedModule],
    config_files: list[ScannedFile],
    max_deps: float,
) -> Finding | None:
    """Detect excessive external dependency count relative to SLOC (`OVER-003`)."""
    total_sloc = sum(m.sloc for m in modules)
    dep_count = count_production_dependencies(config_files)
    if total_sloc <= 300 or dep_count == 0:
        return None
    deps_per_kloc = dep_count / (total_sloc / 1000.0)
    if deps_per_kloc <= max_deps:
        return None
    return Finding(
        rule_id="OVER-003",
        pillar="complexity",
        severity=Severity.LOW,
        title="Exceso de dependencias externas respecto al código",
        message=f"{dep_count} dependencias para {total_sloc} SLOC ({deps_per_kloc:.1f} deps/KLOC).",
        file_path=config_files[0].rel_path if config_files else modules[0].rel_path,
        line_start=1,
        line_end=1,
        measured_value=round(deps_per_kloc, 1),
        threshold=max_deps,
        recommendation="Revisa si existen librerías redundantes o reemplazables por utilidades estándar.",
    )
