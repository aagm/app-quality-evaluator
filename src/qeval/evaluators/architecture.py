"""Graph analysis, Tarjan SCC cycle detection, and dependency counting helpers."""

from __future__ import annotations

from collections import deque
import fnmatch
import json
from pathlib import Path
import tomllib

from qeval.models import Finding, Severity
from qeval.parsers.base import ParsedModule
from qeval.scanner import ScannedFile

DEFAULT_DOMAIN_DIRS: tuple[str, ...] = ("domain", "models")
DEFAULT_UPPER_DIRS: tuple[str, ...] = ("api", "routes", "controllers", "views", "cli", "ui")


def _module_targets(mod: ParsedModule, node_set: set[str]) -> set[str]:
    """Return unique internal module targets imported by `mod`."""
    targets: set[str] = set()
    for edge in mod.imports:
        target = edge.target_module
        if target in node_set and target != mod.rel_path:
            targets.add(target)
    return targets


def _instability_ratio(ca_val: int, ce_val: int) -> float:
    """Compute Robert C. Martin instability metric `Ce / (Ca + Ce)`."""
    denom = ca_val + ce_val
    return (ce_val / denom) if denom > 0 else 0.0


def build_dependency_graph(
    modules: list[ParsedModule],
) -> tuple[dict[str, set[str]], dict[str, int], dict[str, int], dict[str, float], int]:
    """Construct internal module adjacency list and compute `Ca`, `Ce`, and instability."""
    nodes = [mod.rel_path for mod in modules]
    node_set = set(nodes)
    adj = {mod.rel_path: _module_targets(mod, node_set) for mod in modules}

    ca = {node: 0 for node in nodes}
    ce = {src: len(targets) for src, targets in adj.items()}
    for targets in adj.values():
        for dst in targets:
            ca[dst] += 1

    instability = {node: _instability_ratio(ca[node], ce[node]) for node in nodes}
    return adj, ca, ce, instability, sum(ce.values())


def _tarjan_step(
    node: str,
    adj: dict[str, set[str]],
    state: dict[str, object],
    sccs: list[list[str]],
) -> None:
    """Recursive Tarjan DFS step operating on shared traversal state."""
    indices: dict[str, int] = state["indices"]  # type: ignore[assignment]
    lowlink: dict[str, int] = state["lowlink"]  # type: ignore[assignment]
    stack: list[str] = state["stack"]  # type: ignore[assignment]
    on_stack: set[str] = state["on_stack"]  # type: ignore[assignment]
    counter = int(state["counter"])  # type: ignore[arg-type]

    indices[node] = lowlink[node] = counter
    state["counter"] = counter + 1
    stack.append(node)
    on_stack.add(node)

    for neighbor in sorted(adj.get(node, set())):
        if neighbor not in indices:
            _tarjan_step(neighbor, adj, state, sccs)
            lowlink[node] = min(lowlink[node], lowlink[neighbor])
        elif neighbor in on_stack:
            lowlink[node] = min(lowlink[node], indices[neighbor])

    if lowlink[node] == indices[node]:
        comp: list[str] = []
        while True:
            member = stack.pop()
            on_stack.remove(member)
            comp.append(member)
            if member == node:
                break
        if len(comp) >= 2:
            sccs.append(sorted(comp))


def find_tarjan_sccs(adj: dict[str, set[str]]) -> list[list[str]]:
    """Find strongly connected components of size >= 2 using Tarjan's algorithm."""
    state: dict[str, object] = {
        "counter": 0,
        "indices": {},
        "lowlink": {},
        "stack": [],
        "on_stack": set(),
    }
    sccs: list[list[str]] = []
    for node in sorted(adj):
        if node not in state["indices"]:  # type: ignore[operator]
            _tarjan_step(node, adj, state, sccs)
    return sccs


def extract_shortest_cycle(component: list[str], adj: dict[str, set[str]]) -> list[str]:
    """Return a minimal directed cycle inside an SCC without repeating the closing node."""
    comp_set = set(component)
    start = component[0]
    queue: deque[list[str]] = deque([[start]])
    visited: set[str] = set()

    while queue:
        path = queue.popleft()
        for nxt in sorted(adj.get(path[-1], set())):
            if nxt not in comp_set:
                continue
            if nxt == start and len(path) >= 2:
                return path
            if nxt not in visited:
                visited.add(nxt)
                queue.append(path + [nxt])
    return component


def _count_requirements_txt_deps(lines: list[str]) -> int:
    """Count non-comment requirements lines."""
    return sum(1 for raw in lines if raw.strip() and not raw.strip().startswith(("#", "-r", "--")))


def _count_pyproject_deps(content: str) -> int:
    """Count declared `[project].dependencies` entries in `pyproject.toml`."""
    try:
        deps = tomllib.loads(content).get("project", {}).get("dependencies", [])
    except tomllib.TOMLDecodeError:
        return 0
    return len(deps) if isinstance(deps, list) else 0


def _count_package_json_deps(content: str) -> int:
    """Count declared production dependencies in `package.json`."""
    try:
        deps = json.loads(content).get("dependencies", {})
    except json.JSONDecodeError:
        return 0
    return len(deps) if isinstance(deps, dict) else 0


def _count_file_deps(cfg: ScannedFile) -> int:
    """Count declared dependencies in a single manifest file."""
    name = Path(cfg.rel_path).name.lower()
    if name == "requirements.txt":
        return _count_requirements_txt_deps(cfg.lines)
    if name == "pyproject.toml":
        return _count_pyproject_deps(cfg.content)
    if name == "package.json":
        return _count_package_json_deps(cfg.content)
    return 0


def count_production_dependencies(config_files: list[ScannedFile]) -> int:
    """Count declared production dependencies across project manifest files."""
    return sum(_count_file_deps(cfg) for cfg in config_files)


def _matches_layer_segment(rel_path: str, segments: tuple[str, ...]) -> bool:
    """Return True if any directory segment in `rel_path` matches `segments`."""
    dir_parts = set(Path(rel_path.lower()).parts[:-1])
    return any(seg in dir_parts for seg in segments)


def _edge_violates_rule(src: str, dst: str, rule: dict[str, str]) -> bool:
    """Check whether `(src, dst)` matches a custom `forbidden_imports` rule."""
    from_pat = rule.get("from_pattern", "")
    to_pat = rule.get("to_pattern", "")
    return fnmatch.fnmatch(src, from_pat) and fnmatch.fnmatch(dst, to_pat)


def check_layer_boundaries(
    adj: dict[str, set[str]],
    forbidden_rules: list[dict[str, str]],
) -> list[Finding]:
    """Detect `ARCH-003` violations across default (`domain -> api`) and custom layer rules."""
    findings: list[Finding] = []
    for src, targets in sorted(adj.items()):
        src_is_domain = _matches_layer_segment(src, DEFAULT_DOMAIN_DIRS)
        for dst in sorted(targets):
            default_violation = src_is_domain and _matches_layer_segment(dst, DEFAULT_UPPER_DIRS)
            custom_violation = any(_edge_violates_rule(src, dst, rule) for rule in forbidden_rules)
            if default_violation or custom_violation:
                findings.append(
                    Finding(
                        rule_id="ARCH-003",
                        pillar="complexity",
                        severity=Severity.HIGH,
                        title="Violación de frontera entre capas arquitectónicas",
                        message=f"El módulo '{src}' importa directamente a la capa superior/prohibida '{dst}'.",
                        file_path=src,
                        line_start=1,
                        line_end=1,
                        recommendation="Invierte la dependencia mediante interfaces en `domain` o desacopla con eventos.",
                    )
                )
    return findings
