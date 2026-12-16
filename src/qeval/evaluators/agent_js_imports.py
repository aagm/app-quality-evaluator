"""`AGENT-002` for JavaScript/TypeScript: imports that resolve to no file or declared package."""

from __future__ import annotations

import json
from pathlib import Path
import re

from qeval.evaluators.agent_common import agent_finding
from qeval.models import Finding, Severity
from qeval.parsers.base import ParsedModule, ProjectContext

_JSON_COMMENT_RE = re.compile(r"(?m)^\s*//[^\n]*|/\*.*?\*/", re.DOTALL)
_JSON_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")

NODE_BUILTINS: frozenset[str] = frozenset(
    {
        "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto",
        "dgram", "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2", "https",
        "inspector", "module", "net", "os", "path", "perf_hooks", "process", "punycode", "querystring",
        "readline", "repl", "stream", "string_decoder", "sys", "timers", "tls", "trace_events", "tty",
        "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib", "test",
    }
)
JS_RESOLVE_SUFFIXES: tuple[str, ...] = (
    "", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".json", ".d.ts",
    "/index.ts", "/index.tsx", "/index.js", "/index.jsx", "/index.mjs", "/index.d.ts",
)
_JS_TO_TS_EXT: dict[str, tuple[str, ...]] = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}


def load_loose_json(path: Path) -> dict[str, object]:
    """Read JSON, falling back to tolerate comments and trailing commas (tsconfig style)."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    for candidate in (text, _JSON_TRAILING_COMMA_RE.sub(r"\1", _JSON_COMMENT_RE.sub("", text))):
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        return data if isinstance(data, dict) else {}
    return {}


def js_package_name(spec: str) -> str:
    """Return the npm package name of a bare import specifier (`@scope/pkg/sub` -> `@scope/pkg`)."""
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") and len(parts) > 1 else parts[0]


def _typed_module(types_package: str) -> str:
    """Module described by an `@types/` package: `@types/k6` -> `k6`, `@types/babel__core` -> `@babel/core`."""
    name = types_package.removeprefix("@types/")
    scope, sep, rest = name.partition("__")
    return f"@{scope}/{rest}" if sep else name


class JsImportChecker:
    """Resolve JS/TS imports against files on disk, package.json manifests and tsconfig aliases."""

    def __init__(self, context: ProjectContext) -> None:
        self.root = context.root_path
        manifests = [c.path for c in context.config_files if Path(c.rel_path).name == "package.json"]
        self.enabled = bool(manifests)
        self.declared: set[str] = set()
        for manifest in manifests:
            self._register_manifest(manifest)
        self.alias_prefixes: list[str] = []
        self.base_urls: list[Path] = []
        for tsconfig in self.root.glob("**/tsconfig*.json"):
            if "node_modules" not in tsconfig.parts:
                self._register_tsconfig(tsconfig)

    def _register_manifest(self, path: Path) -> None:
        """Add every dependency key and the package's own name from one package.json."""
        data = load_loose_json(path)
        if data.get("name"):
            self.declared.add(str(data["name"]))
        for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            deps = data.get(section)
            if isinstance(deps, dict):
                self.declared.update(str(k) for k in deps)
                self.declared.update(_typed_module(str(k)) for k in deps if str(k).startswith("@types/"))

    def _register_tsconfig(self, path: Path) -> None:
        """Register `compilerOptions.paths` alias prefixes and `baseUrl` roots."""
        options = load_loose_json(path).get("compilerOptions", {})
        if not isinstance(options, dict):
            return
        paths = options.get("paths", {})
        if isinstance(paths, dict):
            self.alias_prefixes.extend(str(k).rstrip("*") for k in paths)
        if options.get("baseUrl"):
            self.base_urls.append(path.parent / str(options["baseUrl"]))

    def check(self, mod: ParsedModule) -> list[Finding]:
        """Return `AGENT-002` findings for one parsed JS/TS module."""
        if not self.enabled:
            return []
        return [
            agent_finding("AGENT-002", Severity.HIGH, mod, edge.line, problem)
            for edge in mod.imports
            if (problem := self._resolve_problem(mod, edge.raw_import.strip())) is not None
        ]

    def _resolve_problem(self, mod: ParsedModule, spec: str) -> tuple[str, str, str] | None:
        """Return `(title, message, recommendation)` when `spec` cannot be resolved."""
        if not spec or spec.startswith(("$", "#", "~", "@/", "/")) or ":" in spec:
            return None
        if spec.startswith("."):
            if self._relative_exists(mod, spec):
                return None
            return (
                f"Import no resoluble: `{spec}`",
                f"La ruta relativa `{spec}` no corresponde a ningún archivo del proyecto.",
                "Corrige la ruta o crea el módulo antes de importarlo.",
            )
        if self._bare_exists(spec):
            return None
        pkg = js_package_name(spec)
        return (
            f"Import no resoluble: paquete `{pkg}` no declarado",
            f"`{pkg}` no figura en ningún package.json, no es un módulo de Node ni un alias de tsconfig.",
            "Si es una dependencia real, añádela a package.json; si no existe, sustitúyela por una API real.",
        )

    def _relative_exists(self, mod: ParsedModule, spec: str) -> bool:
        """Resolve a relative specifier on disk, including TS files imported with `.js` extensions."""
        target = (self.root / Path(mod.rel_path).parent / spec).resolve()
        candidates = [Path(f"{target}{suffix}") for suffix in JS_RESOLVE_SUFFIXES]
        for js_ext, ts_exts in _JS_TO_TS_EXT.items():
            if target.name.endswith(js_ext):
                candidates.extend(target.with_name(target.name[: -len(js_ext)] + ext) for ext in ts_exts)
        return target.is_file() or any(c.is_file() for c in candidates)

    def _bare_exists(self, spec: str) -> bool:
        """Resolve a bare specifier against manifests, Node built-ins, node_modules and aliases."""
        pkg = js_package_name(spec)
        if pkg in self.declared or pkg in NODE_BUILTINS or pkg.startswith("@types/"):
            return True
        if any(prefix and spec.startswith(prefix) for prefix in self.alias_prefixes):
            return True
        if (self.root / "node_modules" / pkg).exists():
            return True
        return any(Path(f"{base / spec}{suffix}").is_file() for base in self.base_urls for suffix in JS_RESOLVE_SUFFIXES)
