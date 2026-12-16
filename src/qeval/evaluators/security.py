"""Evaluator for Pillar 4: Security (`SEC-001` through `SEC-004`)."""

from __future__ import annotations

import ast
from pathlib import Path
import re

from qeval.evaluators.base import BaseEvaluator
from qeval.evaluators.osv_client import scan_live_osv_vulnerabilities
from qeval.evaluators.security_rules import (
    SENSITIVE_RANDOM_LINE_RE,
    scan_non_python_sast,
    scan_secrets_in_file,
    scan_unpinned_dependencies,
    scan_vulnerable_dependencies,
)
from qeval.models import Finding, MetricValue, PillarRawResult, Severity
from qeval.parsers.base import ProjectContext
from qeval.scanner import ScannedFile

SQL_KEYWORD_RE = re.compile(r"\b(?:SELECT|INSERT|UPDATE|DELETE|DROP|ALTER)\b", re.IGNORECASE)


def _call_name(node: ast.AST) -> str:
    """Resolve dotted name of a call target AST node."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _call_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _joined_str_has_sql(node: ast.JoinedStr) -> bool:
    """Return True if an f-string contains SQL keywords."""
    joined = "".join(
        part.value for part in node.values if isinstance(part, ast.Constant) and isinstance(part.value, str)
    )
    return bool(SQL_KEYWORD_RE.search(joined))


def _binop_has_sql(node: ast.BinOp) -> bool:
    """Return True if a string `+`/`%` expression embeds SQL keywords."""
    if not isinstance(node.op, (ast.Add, ast.Mod)):
        return False
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str) and SQL_KEYWORD_RE.search(child.value):
            return True
    return False


def _format_call_has_sql(node: ast.Call) -> bool:
    """Return True if `"...".format(...)` embeds SQL keywords."""
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "format"):
        return False
    val = node.func.value
    return isinstance(val, ast.Constant) and isinstance(val.value, str) and bool(SQL_KEYWORD_RE.search(val.value))


def _is_dynamic_sql_expr(node: ast.AST) -> bool:
    """Check whether an AST expression dynamically interpolates strings containing SQL keywords."""
    if isinstance(node, ast.JoinedStr):
        return _joined_str_has_sql(node)
    if isinstance(node, ast.BinOp):
        return _binop_has_sql(node)
    if isinstance(node, ast.Call):
        return _format_call_has_sql(node)
    return False


def _has_keyword_true(node: ast.Call, arg_name: str) -> bool:
    """Check whether keyword argument `arg_name=True` is set on `ast.Call`."""
    return any(
        kw.arg == arg_name and isinstance(kw.value, ast.Constant) and kw.value.value is True
        for kw in node.keywords
    )


def _has_keyword_false(node: ast.Call, arg_name: str) -> bool:
    """Check whether keyword argument `arg_name=False` is set on `ast.Call`."""
    return any(
        kw.arg == arg_name and isinstance(kw.value, ast.Constant) and kw.value.value is False
        for kw in node.keywords
    )


def _is_dynamic_expr(node: ast.AST) -> bool:
    """Return True if an AST expression constructs a string dynamically."""
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return True
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"


class _PythonSecurityVisitor(ast.NodeVisitor):
    """AST visitor detecting `SEC-002`, `SEC-003`, and `SEC-004` issues in Python files."""

    def __init__(self, scanned: ScannedFile) -> None:
        self.scanned = scanned
        self.findings: list[Finding] = []
        self.tainted_sql_vars: set[str] = set()
        self.tainted_cmd_vars: set[str] = set()
        self.xml_prefixes: set[str] = set()
        self.xml_funcs: set[str] = set()

    def _add(self, rule_id: str, severity: Severity, title: str, detail: tuple[str, int, str]) -> None:
        """Append a `Finding` (`detail` is `(message, line, recommendation)`)."""
        message, line, recommendation = detail
        self.findings.append(
            Finding(
                rule_id=rule_id,
                pillar="security",
                severity=severity,
                title=title,
                message=message,
                file_path=self.scanned.rel_path,
                line_start=line,
                line_end=line,
                recommendation=recommendation,
            )
        )

    def visit_Import(self, node: ast.Import) -> None:
        """Track imports of standard `xml.etree.ElementTree`."""
        for alias in node.names:
            if alias.name in ("xml.etree.ElementTree", "xml.etree.cElementTree"):
                self.xml_prefixes.add(alias.asname or alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Track `from xml.etree.ElementTree import ...` aliases."""
        if node.module in ("xml.etree.ElementTree", "xml.etree.cElementTree"):
            for alias in node.names:
                self.xml_funcs.add(alias.asname or alias.name)

    def visit_Assert(self, node: ast.Assert) -> None:
        """Flag `assert` statements inside production source modules (`SEC-004`)."""
        self._add(
            "SEC-004",
            Severity.LOW,
            "Uso de `assert` en código de producción",
            (
                f"Sentencia `assert` en '{self.scanned.rel_path}:{node.lineno}' (se omite con `python -O`).",
                node.lineno,
                "Reemplaza `assert` productivos por validaciones `if ...: raise ValueError(...)`.",
            ),
        )
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        """Detect `DEBUG = True` and track intra-procedural tainted SQL/command variables."""
        for target in node.targets:
            if not isinstance(target, ast.Name):
                continue
            if target.id == "DEBUG" and isinstance(node.value, ast.Constant) and node.value.value is True:
                self._add(
                    "SEC-004",
                    Severity.MEDIUM,
                    "Modo DEBUG activado en código fuente",
                    (
                        f"`DEBUG = True` encontrado en '{self.scanned.rel_path}:{node.lineno}'.",
                        node.lineno,
                        "Lee DEBUG desde variables de entorno con valor por defecto `False`.",
                    ),
                )
            if _is_dynamic_sql_expr(node.value):
                self.tainted_sql_vars.add(target.id)
            elif isinstance(node.value, ast.Constant):
                self.tainted_sql_vars.discard(target.id)
                self.tainted_cmd_vars.discard(target.id)
            if _is_dynamic_expr(node.value):
                self.tainted_cmd_vars.add(target.id)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        """Inspect AST function calls for dangerous sinks, weak crypto, and CORS issues."""
        name = _call_name(node.func)
        leaf = name.split(".")[-1]
        line_text = self.scanned.lines[node.lineno - 1] if 1 <= node.lineno <= len(self.scanned.lines) else ""

        self._check_dangerous_exec(node, name, leaf)
        self._check_sql_and_deserialization(node, name, leaf)
        self._check_xml_and_archives(node, name, leaf)
        self._check_crypto_and_tls(node, name, leaf, line_text)
        self._check_cors(node, name)
        self.generic_visit(node)

    def _check_subprocess_shell(self, node: ast.Call, name: str, is_const: bool) -> None:
        """Flag `subprocess(..., shell=True)` prioritizing tainted command strings."""
        arg0 = node.args[0] if node.args else None
        is_tainted = isinstance(arg0, ast.Name) and arg0.id in self.tainted_cmd_vars
        sev = Severity.CRITICAL if (not is_const or is_tainted) else Severity.HIGH
        self._add(
            "SEC-002",
            sev,
            "Ejecución de subproceso con `shell=True`",
            (f"`{name}(..., shell=True)` en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Pasa el comando como lista y usa `shell=False`."),
        )

    def _check_dangerous_exec(self, node: ast.Call, name: str, leaf: str) -> None:
        """Detect `eval`, `exec`, `os.system`, and `subprocess(..., shell=True)`."""
        is_const = bool(node.args and isinstance(node.args[0], ast.Constant))
        if name in ("eval", "exec"):
            sev = Severity.MEDIUM if is_const else Severity.HIGH
            self._add("SEC-002", sev, f"Ejecución dinámica insegura mediante `{name}()`", (f"Uso de `{name}()` en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Evita `eval`/`exec`; usa `ast.literal_eval`."))
            return
        if name == "os.system":
            self._add("SEC-002", Severity.HIGH, "Ejecución de comandos mediante `os.system()`", (f"`os.system()` detectado en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Usa `subprocess.run([...], shell=False)`."))
            return
        subproc_fns = ("run", "Popen", "call", "check_call", "check_output")
        if name.startswith("subprocess.") and leaf in subproc_fns and _has_keyword_true(node, "shell"):
            self._check_subprocess_shell(node, name, is_const)

    def _check_sql_sink(self, node: ast.Call, leaf: str) -> None:
        """Flag dynamic or intra-procedurally tainted SQL sink invocations."""
        if leaf not in ("execute", "executemany", "raw") or not node.args:
            return
        arg0 = node.args[0]
        tainted = isinstance(arg0, ast.Name) and arg0.id in self.tainted_sql_vars
        if _is_dynamic_sql_expr(arg0) or tainted:
            self._add(
                "SEC-002",
                Severity.CRITICAL,
                "Posible SQL Injection mediante interpolación dinámica",
                (f"Consulta SQL dinámica en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Utiliza consultas parametrizadas (`cursor.execute(sql, params)`)."),
            )

    def _check_sql_and_deserialization(self, node: ast.Call, name: str, leaf: str) -> None:
        """Detect SQL injection sinks (direct or tainted var) and unsafe deserialization."""
        self._check_sql_sink(node, leaf)
        if name in ("pickle.loads", "pickle.load", "marshal.loads", "marshal.load"):
            self._add(
                "SEC-002",
                Severity.HIGH,
                f"Deserialización insegura con `{name}`",
                (f"`{name}()` puede ejecutar código arbitrario.", node.lineno, "Usa formatos seguros como JSON o MsgPack."),
            )
        elif name == "yaml.load" and not any(kw.arg == "Loader" and "Safe" in _call_name(kw.value) for kw in node.keywords):
            self._add(
                "SEC-002",
                Severity.HIGH,
                "Uso de `yaml.load()` sin SafeLoader",
                (f"`yaml.load()` sin `SafeLoader` en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Usa `yaml.safe_load()` o `Loader=yaml.SafeLoader`."),
            )

    def _check_xml_and_archives(self, node: ast.Call, name: str, leaf: str) -> None:
        """Detect unsafe stdlib XML parsing (XXE) and unvalidated `extractall()` (Zip/Tar Slip)."""
        xml_targets = {f"{pref}.{fn}" for pref in self.xml_prefixes for fn in ("fromstring", "parse", "iterparse")}
        if name in xml_targets or name in (self.xml_funcs & {"fromstring", "parse", "iterparse"}):
            self._add(
                "SEC-002",
                Severity.MEDIUM,
                "Parseo XML inseguro mediante `xml.etree.ElementTree`",
                (f"Uso de `{name}()` en '{self.scanned.rel_path}:{node.lineno}' vulnerable a entidades XML.", node.lineno, "Sustituye por `defusedxml.ElementTree`."),
            )
        if leaf == "extractall":
            has_safe_filter = any(
                kw.arg == "filter" and not (isinstance(kw.value, ast.Constant) and kw.value.value == "fully_trusted")
                for kw in node.keywords
            )
            if not has_safe_filter:
                self._add(
                    "SEC-002",
                    Severity.HIGH,
                    "Extracción de archivo sin validación (Zip/Tar Slip)",
                    (f"`{name}()` sin filtro seguro en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Pasa `filter='data'` en `tarfile` o valida rutas antes de extraer."),
                )

    def _check_crypto_and_tls(self, node: ast.Call, name: str, leaf: str, line_text: str) -> None:
        """Detect MD5/SHA1, insecure `random` for secrets, and TLS verification bypass."""
        if name in ("hashlib.md5", "hashlib.sha1"):
            self._add(
                "SEC-003",
                Severity.MEDIUM,
                f"Algoritmo hash criptográficamente débil (`{name}`)",
                (f"Uso de `{name}` en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Usa `hashlib.sha256` o superior."),
            )
        elif name.startswith("random.") and leaf in ("choice", "randint", "random", "randrange") and SENSITIVE_RANDOM_LINE_RE.search(line_text):
            self._add(
                "SEC-003",
                Severity.MEDIUM,
                "Generador pseudoaleatorio no criptográfico para datos sensibles",
                (f"Uso de `{name}` para credenciales/tokens en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Usa el módulo `secrets`."),
            )
        if _has_keyword_false(node, "verify") or name == "ssl._create_unverified_context":
            self._add(
                "SEC-003",
                Severity.HIGH,
                "Validación de certificados TLS/SSL desactivada",
                (f"Desactivación TLS en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Mantén `verify=True`."),
            )

    def _check_cors(self, node: ast.Call, name: str) -> None:
        """Detect wildcard CORS origins."""
        if "CORS" not in name:
            return
        wildcard = any(
            kw.arg in ("allow_origins", "origins")
            and isinstance(kw.value, ast.List)
            and any(isinstance(elt, ast.Constant) and elt.value == "*" for elt in kw.value.elts)
            for kw in node.keywords
        )
        if wildcard:
            sev = Severity.HIGH if _has_keyword_true(node, "allow_credentials") else Severity.MEDIUM
            self._add(
                "SEC-004",
                sev,
                "Configuración CORS permisiva (`*`)",
                (f"CORS abierto con `*` en '{self.scanned.rel_path}:{node.lineno}'.", node.lineno, "Restringe `allow_origins` a dominios confiables."),
            )


_PKG_BACKTICK_RE = re.compile(r"`([^`]+)`")


def _sec005_dedup_key(finding: Finding) -> tuple[str, str]:
    """Extract `(file_path, normalized_pkg_name)` for `SEC-005` deduplication."""
    match = _PKG_BACKTICK_RE.search(finding.title)
    pkg = match.group(1).lower() if match else finding.title.lower()
    return finding.file_path, pkg


def _merge_sec005_findings(offline: list[Finding], live: list[Finding]) -> list[Finding]:
    """Prefer rich live OSV advisories over offline `SEC-005` stubs for the same package."""
    if not live:
        return offline
    non_sec005 = [f for f in offline if f.rule_id != "SEC-005"]
    offline_sec005 = [f for f in offline if f.rule_id == "SEC-005"]
    live_keys = {_sec005_dedup_key(f) for f in live}
    kept_offline = [f for f in offline_sec005 if _sec005_dedup_key(f) not in live_keys]
    return non_sec005 + kept_offline + live


class SecurityEvaluator(BaseEvaluator):
    """Evaluates secrets (`SEC-001`), SAST (`SEC-002`), crypto (`SEC-003`), hygiene (`SEC-004`), and SCA (`SEC-005`)."""

    pillar = "security"

    def __init__(
        self,
        strict_tools: bool = False,
        live_vulns: bool = False,
        osv_fetcher: object | None = None,
        osv_cache_path: Path | None = None,
    ) -> None:
        self.strict_tools = strict_tools
        self.live_vulns = live_vulns
        self.osv_fetcher = osv_fetcher
        self.osv_cache_path = osv_cache_path

    def _unignored_secret_findings(self, sensitive_files: list[str]) -> list[Finding]:
        """Build `CRITICAL SEC-001` findings for tracked `.env`/key files outside `.gitignore`."""
        return [
            Finding(
                rule_id="SEC-001",
                pillar=self.pillar,
                severity=Severity.CRITICAL,
                title="Archivo sensible expuesto fuera de `.gitignore`",
                message=f"El archivo '{rel_path}' existe en el árbol y no está listado en `.gitignore`.",
                file_path=rel_path,
                line_start=1,
                line_end=1,
                recommendation="Añade el archivo a `.gitignore` y rota cualquier credencial contenida.",
            )
            for rel_path in sensitive_files
        ]

    def evaluate(self, context: ProjectContext) -> PillarRawResult:
        """Scan source and config files for security vulnerabilities and credential leaks."""
        findings = self._unignored_secret_findings(context.scan_result.sensitive_unignored_files)

        for scanned in context.scan_result.source_files + context.scan_result.config_files:
            findings.extend(self._scan_single_file(scanned))

        if self.live_vulns or self.osv_fetcher is not None:
            live = scan_live_osv_vulnerabilities(
                context.scan_result.config_files,
                fetcher=self.osv_fetcher,
                cache_path=self.osv_cache_path,
                strict_tools=self.strict_tools,
            )
            findings = _merge_sec005_findings(findings, live)

        filtered = self.filter_findings(findings, context)
        crit_count = sum(1 for f in filtered if f.severity == Severity.CRITICAL)
        high_count = sum(1 for f in filtered if f.severity == Severity.HIGH)

        metrics = [
            MetricValue("SEC-001", "Critical Vulnerabilities & Secrets", crit_count, "issues", "PASS" if crit_count == 0 else "FAIL"),
            MetricValue("SEC-002", "High Security Issues", high_count, "issues", "PASS" if high_count == 0 else "FAIL"),
        ]
        return PillarRawResult(pillar=self.pillar, metrics=metrics, findings=filtered, metric_scores=[])

    def _scan_single_file(self, scanned: ScannedFile) -> list[Finding]:
        """Run secret, SAST, and manifest dependency scans on one file."""
        findings = scan_secrets_in_file(scanned)
        if scanned.language == "python" and scanned.category == "source":
            try:
                visitor = _PythonSecurityVisitor(scanned)
                visitor.visit(ast.parse(scanned.content, filename=scanned.rel_path))
                findings.extend(visitor.findings)
            except SyntaxError:
                pass
        elif Path(scanned.rel_path).name.lower() not in ("uv.lock", "package-lock.json", "cargo.lock"):
            findings.extend(scan_non_python_sast(scanned))

        if scanned.category == "config":
            findings.extend(scan_unpinned_dependencies(scanned))
            findings.extend(scan_vulnerable_dependencies(scanned))
        return findings
