"""Live multi-ecosystem SCA client querying OSV.dev batch API with 24h local caching."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import time
import tomllib
from typing import Any, Callable
import urllib.error
import urllib.request

from qeval.evaluators.coverage_parsers import ToolExecutionError
from qeval.evaluators.security_rules import PINNED_REQ_RE
from qeval.models import Finding, Severity
from qeval.scanner import ScannedFile

OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"
DEFAULT_TTL_SECONDS = 86_400
_EXACT_NPM_VER_RE = re.compile(r"^[=^~]?\s*(\d+\.\d+\.\d+(?:[-+.\w]*)?)$")


@dataclass(frozen=True)
class DependencyRecord:
    """Resolved dependency coordinate mapped to a manifest or lockfile."""

    name: str
    version: str
    ecosystem: str
    file_path: str
    line: int = 1

    @property
    def cache_key(self) -> str:
        """Stable OSV lookup cache key."""
        return f"{self.ecosystem}:{self.name.lower()}:{self.version}"


def _extract_toml_lock_deps(cfg: ScannedFile, ecosystem: str) -> list[DependencyRecord]:
    """Extract `[[package]]` coordinates from `uv.lock` or `Cargo.lock`."""
    try:
        packages = tomllib.loads(cfg.content).get("package", [])
    except tomllib.TOMLDecodeError:
        return []
    if not isinstance(packages, list):
        return []
    records: list[DependencyRecord] = []
    for pkg in packages:
        if not isinstance(pkg, dict):
            continue
        name = str(pkg.get("name", "")).strip()
        version = str(pkg.get("version", "")).strip()
        if name and version:
            records.append(DependencyRecord(name=name, version=version, ecosystem=ecosystem, file_path=cfg.rel_path))
    return records


def _extract_uv_lock_deps(cfg: ScannedFile) -> list[DependencyRecord]:
    return _extract_toml_lock_deps(cfg, "PyPI")


def _extract_cargo_lock_deps(cfg: ScannedFile) -> list[DependencyRecord]:
    return _extract_toml_lock_deps(cfg, "crates.io")


def _extract_requirements_deps(cfg: ScannedFile) -> list[DependencyRecord]:
    """Extract pinned `==`/`~=` packages from `requirements.txt`."""
    records: list[DependencyRecord] = []
    for idx, raw in enumerate(cfg.lines, start=1):
        if match := PINNED_REQ_RE.match(raw):
            records.append(
                DependencyRecord(name=match.group(1), version=match.group(2), ecosystem="PyPI", file_path=cfg.rel_path, line=idx)
            )
    return records


def _extract_pyproject_deps(cfg: ScannedFile) -> list[DependencyRecord]:
    """Extract pinned `[project].dependencies` from `pyproject.toml`."""
    try:
        deps = tomllib.loads(cfg.content).get("project", {}).get("dependencies", [])
    except tomllib.TOMLDecodeError:
        return []
    if not isinstance(deps, list):
        return []
    records: list[DependencyRecord] = []
    for item in deps:
        if match := PINNED_REQ_RE.match(str(item)):
            records.append(DependencyRecord(name=match.group(1), version=match.group(2), ecosystem="PyPI", file_path=cfg.rel_path))
    return records


def _extract_npm_manifest_deps(cfg: ScannedFile) -> list[DependencyRecord]:
    """Extract semver-pinned dependencies from `package.json`."""
    try:
        parsed = json.loads(cfg.content)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, dict):
        return []
    records: list[DependencyRecord] = []
    for section in ("dependencies", "devDependencies"):
        mapping = parsed.get(section)
        if not isinstance(mapping, dict):
            continue
        for pkg, raw_ver in mapping.items():
            if match := _EXACT_NPM_VER_RE.match(str(raw_ver).strip()):
                records.append(DependencyRecord(name=pkg, version=match.group(1), ecosystem="npm", file_path=cfg.rel_path))
    return records


def _extract_npm_v2_packages(packages: dict[object, object], rel_path: str) -> list[DependencyRecord]:
    """Extract npm dependencies from lockfile v2/v3 `packages` map."""
    records: list[DependencyRecord] = []
    for path_key, info in packages.items():
        if not path_key or not isinstance(info, dict) or not info.get("version"):
            continue
        pkg_name = str(path_key).split("node_modules/")[-1]
        records.append(DependencyRecord(name=pkg_name, version=str(info["version"]), ecosystem="npm", file_path=rel_path))
    return records


def _extract_npm_v1_deps(deps: dict[object, object], rel_path: str) -> list[DependencyRecord]:
    """Extract npm dependencies from lockfile v1 `dependencies` map."""
    return [
        DependencyRecord(name=str(pkg), version=str(info["version"]), ecosystem="npm", file_path=rel_path)
        for pkg, info in deps.items()
        if isinstance(info, dict) and info.get("version")
    ]


def _extract_npm_lock_deps(cfg: ScannedFile) -> list[DependencyRecord]:
    """Extract resolved npm package versions from lockfile `package-lock.json`."""
    try:
        parsed = json.loads(cfg.content)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, dict):
        return []
    if isinstance(packages := parsed.get("packages"), dict):
        return _extract_npm_v2_packages(packages, cfg.rel_path)
    if isinstance(deps := parsed.get("dependencies"), dict):
        return _extract_npm_v1_deps(deps, cfg.rel_path)
    return []


_DEP_EXTRACTORS: dict[str, Callable[[ScannedFile], list[DependencyRecord]]] = {
    "uv.lock": _extract_uv_lock_deps,
    "cargo.lock": _extract_cargo_lock_deps,
    "requirements.txt": _extract_requirements_deps,
    "pyproject.toml": _extract_pyproject_deps,
    "package.json": _extract_npm_manifest_deps,
    "package-lock.json": _extract_npm_lock_deps,
}


def extract_dependencies(config_files: list[ScannedFile]) -> list[DependencyRecord]:
    """Extract dependency records from supported manifests and lockfiles."""
    records: list[DependencyRecord] = []
    for cfg in config_files:
        extractor = _DEP_EXTRACTORS.get(Path(cfg.rel_path).name.lower())
        if extractor is not None:
            records.extend(extractor(cfg))
    return records


def _load_valid_cache(cache_path: Path, now: float) -> dict[str, dict[str, Any]]:
    """Read fresh (< 24h) OSV cached query entries from JSON."""
    if not cache_path.exists():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if isinstance(v, dict) and (now - float(v.get("ts", 0.0))) <= DEFAULT_TTL_SECONDS
    }


def _save_cache(cache_path: Path, cache: dict[str, dict[str, Any]]) -> None:
    """Persist OSV cache JSON cleanly, ignoring filesystem permission failures."""
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
    except OSError:
        return


def _default_osv_batch_fetch(queries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Send batch POST request to `https://api.osv.dev/v1/querybatch`."""
    payload = json.dumps({"queries": queries}).encode("utf-8")
    req = urllib.request.Request(
        OSV_BATCH_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:  # nosec B310
        decoded = json.loads(resp.read().decode("utf-8"))
    results = decoded.get("results", []) if isinstance(decoded, dict) else []
    return list(results) if isinstance(results, list) else []


def _normalize_fetcher_response(raw_resp: object) -> list[dict[str, Any]]:
    """Accept either OSV `{results: [...]}` dict or direct list of result dicts."""
    if isinstance(raw_resp, dict):
        items = raw_resp.get("results", [])
        return list(items) if isinstance(items, list) else []
    return list(raw_resp) if isinstance(raw_resp, list) else []


def _find_fixed_in_ranges(ranges: object) -> str | None:
    """Find first `fixed` version inside OSV `ranges[].events`."""
    if not isinstance(ranges, list):
        return None
    for rng in ranges:
        events = rng.get("events", []) if isinstance(rng, dict) else []
        for event in events if isinstance(events, list) else []:
            if isinstance(event, dict) and event.get("fixed"):
                return str(event["fixed"])
    return None


def _extract_fixed_version(vuln: dict[str, Any]) -> str | None:
    """Locate first fixed version declared inside OSV `affected[].ranges[].events`."""
    affected = vuln.get("affected", [])
    if not isinstance(affected, list):
        return None
    for aff in affected:
        if isinstance(aff, dict) and (fixed := _find_fixed_in_ranges(aff.get("ranges"))):
            return fixed
    return None


def _vuln_to_finding(dep: DependencyRecord, vuln: dict[str, Any]) -> Finding:
    """Translate a single OSV vulnerability entry into a `SEC-005` `Finding`."""
    vuln_id = str(vuln.get("id", "OSV-ADVISORY"))
    summary = str(vuln.get("summary") or vuln.get("details") or "Vulnerabilidad reportada por OSV.dev.").strip()
    db_sev = str((vuln.get("database_specific") or {}).get("severity", "")).upper()
    severity = Severity.CRITICAL if db_sev == "CRITICAL" else Severity.HIGH
    fixed_ver = _extract_fixed_version(vuln)
    fix_hint = f"Actualiza `{dep.name}` a >= {fixed_ver}." if fixed_ver else f"Actualiza `{dep.name}` a una versión sin el aviso {vuln_id}."
    return Finding(
        rule_id="SEC-005",
        pillar="security",
        severity=severity,
        title=f"Vulnerabilidad OSV (`{dep.name}` {dep.version}): {vuln_id}",
        message=f"[{dep.ecosystem}] `{dep.name}` ({dep.version}) en '{dep.file_path}': {vuln_id} — {summary[:160]}",
        file_path=dep.file_path,
        line_start=dep.line,
        line_end=dep.line,
        recommendation=fix_hint,
    )


def _fetch_uncached_batches(
    missing_deps: list[DependencyRecord],
    fetcher: Callable[[list[dict[str, Any]]], object],
    cache: dict[str, dict[str, Any]],
    now: float,
) -> None:
    """Query OSV in batches for uncached dependencies and populate `cache`."""
    for offset in range(0, len(missing_deps), 500):
        chunk = missing_deps[offset : offset + 500]
        queries = [{"package": {"name": d.name, "ecosystem": d.ecosystem}, "version": d.version} for d in chunk]
        results = _normalize_fetcher_response(fetcher(queries))
        for idx, dep in enumerate(chunk):
            res = results[idx] if idx < len(results) and isinstance(results[idx], dict) else {}
            vulns = res.get("vulns", [])
            cache[dep.cache_key] = {"ts": now, "vulns": vulns if isinstance(vulns, list) else []}


def _collect_cached_findings(deps: list[DependencyRecord], cache: dict[str, dict[str, Any]]) -> list[Finding]:
    """Build `SEC-005` findings for all dependencies present with vulns in `cache`."""
    findings: list[Finding] = []
    for dep in deps:
        vulns = cache.get(dep.cache_key, {}).get("vulns", [])
        findings.extend(_vuln_to_finding(dep, vuln) for vuln in vulns if isinstance(vuln, dict))
    return findings


def scan_live_osv_vulnerabilities(
    config_files: list[ScannedFile],
    fetcher: object | None = None,
    cache_path: Path | None = None,
    strict_tools: bool = False,
) -> list[Finding]:
    """Query OSV.dev (with 24h JSON cache) for active CVEs/GHSAs across project dependencies."""
    deps = extract_dependencies(config_files)
    if not deps:
        return []

    resolved_cache = cache_path or (Path.home() / ".cache" / "qeval" / "osv_cache.json")
    now = time.time()
    cache = _load_valid_cache(resolved_cache, now)
    missing = {dep.cache_key: dep for dep in deps if dep.cache_key not in cache}

    if missing:
        active_fetcher = fetcher if callable(fetcher) else _default_osv_batch_fetch
        try:
            _fetch_uncached_batches(list(missing.values()), active_fetcher, cache, now)
            _save_cache(resolved_cache, cache)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
            if strict_tools:
                raise ToolExecutionError(f"Error consultando API de OSV.dev: {exc}") from exc
            return []

    return _collect_cached_findings(deps, cache)
