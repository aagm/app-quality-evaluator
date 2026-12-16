"""Regex, entropy, non-Python SAST, and manifest hygiene security scanners."""

from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import re
import tomllib

from qeval.models import Finding, Severity
from qeval.scanner import SENSITIVE_SAFE_EXCEPTIONS, ScannedFile

SECRET_SIGNATURES: tuple[tuple[str, re.Pattern[str], Severity], ...] = (
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), Severity.CRITICAL),
    ("Google/Gemini API Key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"), Severity.CRITICAL),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"), Severity.CRITICAL),
    ("Stripe Live Secret", re.compile(r"\bsk_live_[0-9a-zA-Z]{16,}\b"), Severity.CRITICAL),
    ("Private Key Header", re.compile(r"-----BEGIN\s+(?:[A-Z]+\s+)?PRIVATE\s+KEY-----"), Severity.CRITICAL),
    (
        "Credentialed URL",
        re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[A-Za-z0-9._-]+:[^/\s@\"'`]{3,}@[A-Za-z0-9.-]+"),
        Severity.CRITICAL,
    ),
    (
        "JWT Token Literal",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        Severity.HIGH,
    ),
)

SECRET_ASSIGN_RE = re.compile(
    r"""(?:api[_-]?key|secret[_-]?key?|auth[_-]?token|access[_-]?token|password|passwd|private[_-]?key)\s*[:=]\s*['"]([^'"]{16,})['"]""",
    re.IGNORECASE,
)
SAFE_SECRET_HINTS = ("changeme", "example", "placeholder", "your_", "dummy", "sample", "xxxx", "<")
# Prose, not a key: spaces and closing punctuation ("Enter your old password."). A bare passphrase
# ("correct horse battery staple") has no closing punctuation and is still reported.
SENTENCE_RE = re.compile(r"\S\s+\S.*[.!?:…]\s*$", re.DOTALL)
# Environment files committed on purpose for automated tests (`.env.test`, `.env.test.containers`, `.env.ci`).
TEST_ENV_FILE_RE = re.compile(r"^\.env\.(?:test|testing|ci|e2e)(?:\..+)?$", re.IGNORECASE)
LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "host.docker.internal"})
SENSITIVE_RANDOM_LINE_RE = re.compile(r"\b(?:token|secret|password|passwd|session|nonce|otp|api_key)\b", re.IGNORECASE)

JS_XSS_RE = re.compile(r"dangerouslySetInnerHTML|\.innerHTML\s*=|\bdocument\.write\s*\(")
JS_DANGEROUS_EXEC_RE = re.compile(r"\beval\s*\(|new\s+Function\s*\(|child_process\.exec\s*\(")
JS_SQLI_RE = re.compile(r"\.query\s*\(\s*`[^`]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^`]*\$\{", re.IGNORECASE)
JS_WEAK_HASH_RE = re.compile(r"createHash\s*\(\s*['\"](?:md5|sha1)['\"]\s*\)")
JS_TLS_OFF_RE = re.compile(r"rejectUnauthorized\s*:\s*false")
DEBUG_TRUE_RE = re.compile(r"^\s*DEBUG\s*=\s*(?:True|true|1)\b")
CORS_WILDCARD_RE = re.compile(r"""(?:allow_origins\s*=\s*\[\s*['"]\*['"]\s*\]|origin\s*:\s*['"]\*['"])""")


def shannon_entropy(text: str) -> float:
    """Compute Shannon entropy in bits per character."""
    if not text:
        return 0.0
    counts = Counter(text)
    length = len(text)
    return -sum((freq / length) * math.log2(freq / length) for freq in counts.values())


def _sec_finding(
    rule_id: str,
    severity: Severity,
    title: str,
    message: str,
    location: tuple[str, int],
) -> Finding:
    """Construct a security `Finding` with a generic remediation fallback."""
    recommendations = {
        "SEC-001": "Elimina la credencial del código fuente y cárgala desde variables de entorno.",
        "SEC-002": "Usa consultas parametrizadas, APIs seguras y evita ejecución dinámica.",
        "SEC-003": "Usa `secrets` / `crypto.randomBytes`, SHA-256+ y mantén validación TLS activa.",
        "SEC-004": "Desactiva DEBUG en producción, restringe CORS y fija versiones de dependencias.",
        "SEC-005": "Actualiza la dependencia a una versión igual o superior a la versión mínima parcheada.",
    }
    return Finding(
        rule_id=rule_id,
        pillar="security",
        severity=severity,
        title=title,
        message=message,
        file_path=location[0],
        line_start=location[1],
        line_end=location[1],
        recommendation=recommendations.get(rule_id, ""),
    )


def _is_placeholder_url(matched_url: str) -> bool:
    """Return True if credentialed URL uses env-var interpolation or placeholder hints."""
    if "${" in matched_url or re.search(r":[$][A-Za-z_]\w*@", matched_url):
        return True
    lowered = matched_url.lower()
    return any(hint in lowered for hint in SAFE_SECRET_HINTS)


def _is_local_host(host: str) -> bool:
    """Loopback, Docker host alias, or a single-label name (a docker-compose service such as `database`)."""
    host = host.lower().rstrip(".")
    return host in LOCAL_HOSTS or host.startswith("127.") or "." not in host


def _test_env_url_finding(scanned: ScannedFile, idx: int, matched_url: str) -> Finding | None:
    """LOW instead of CRITICAL for a local test database URL in a committed test env file."""
    if not TEST_ENV_FILE_RE.match(Path(scanned.rel_path).name):
        return None
    host = matched_url.rsplit("@", 1)[-1]
    if not _is_local_host(host):
        return None
    return _sec_finding(
        "SEC-001",
        Severity.LOW,
        "Credencial de un entorno de pruebas local (Credentialed URL)",
        f"URL con credenciales hacia un servidor local o interno (`{host}`) en el archivo de pruebas "
        f"'{scanned.rel_path}:{idx}'. No da acceso a nada fuera de la máquina o la red de pruebas.",
        (scanned.rel_path, idx),
    )


def _match_line_secret(scanned: ScannedFile, idx: int, line: str) -> Finding | None:
    """Check one line for known secret signatures or high-entropy credential literals."""
    for label, pattern, sev in SECRET_SIGNATURES:
        sig_match = pattern.search(line)
        if sig_match:
            if label == "Credentialed URL" and _is_placeholder_url(sig_match.group(0)):
                continue
            if label == "Credentialed URL" and (local := _test_env_url_finding(scanned, idx, sig_match.group(0))):
                return local
            return _sec_finding(
                "SEC-001",
                sev,
                f"Secreto hardcodeado detectado ({label})",
                f"Posible '{label}' literal en '{scanned.rel_path}:{idx}'.",
                (scanned.rel_path, idx),
            )

    assign_match = SECRET_ASSIGN_RE.search(line)
    if not assign_match:
        return None
    candidate = assign_match.group(1)
    if any(hint in candidate.lower() for hint in SAFE_SECRET_HINTS) or SENTENCE_RE.search(candidate):
        return None
    entropy = shannon_entropy(candidate)
    if entropy <= 3.8:
        return None
    finding = _sec_finding(
        "SEC-001",
        Severity.HIGH,
        "Literal de alta entropía asignado a variable sensible",
        f"Posible secreto (entropía={entropy:.2f}) en '{scanned.rel_path}:{idx}'.",
        (scanned.rel_path, idx),
    )
    finding.measured_value = round(entropy, 2)
    finding.threshold = 3.8
    return finding


def scan_secrets_in_file(scanned: ScannedFile) -> list[Finding]:
    """Scan lines of `scanned` for hardcoded secret signatures and high-entropy credentials."""
    if Path(scanned.rel_path).name.lower() in SENSITIVE_SAFE_EXCEPTIONS:
        return []
    findings: list[Finding] = []
    for idx, line in enumerate(scanned.lines, start=1):
        match = _match_line_secret(scanned, idx, line)
        if match is not None:
            findings.append(match)
    return findings


NON_PYTHON_LINE_RULES: tuple[tuple[str, re.Pattern[str], Severity, str, str], ...] = (
    ("SEC-002", JS_SQLI_RE, Severity.CRITICAL, "Posible SQL Injection en template literal", "Interpolación directa en `.query()`"),
    ("SEC-002", JS_XSS_RE, Severity.HIGH, "Posible vector XSS (DOM / HTML sin sanitizar)", "Asignación DOM insegura detectada"),
    ("SEC-002", JS_DANGEROUS_EXEC_RE, Severity.HIGH, "Ejecución dinámica o de comandos peligrosa", "Llamada peligrosa detectada"),
    ("SEC-003", JS_WEAK_HASH_RE, Severity.MEDIUM, "Algoritmo hash débil (MD5/SHA1)", "Hash débil detectado"),
    ("SEC-003", JS_TLS_OFF_RE, Severity.HIGH, "Validación TLS deshabilitada", "`rejectUnauthorized: false` detectado"),
    ("SEC-004", DEBUG_TRUE_RE, Severity.MEDIUM, "Modo DEBUG activado en configuración", "`DEBUG = True` detectado"),
    ("SEC-004", CORS_WILDCARD_RE, Severity.MEDIUM, "Configuración CORS permisiva (`*`)", "Origen CORS `*` detectado"),
)


def _check_non_python_line(rel_path: str, idx: int, line: str) -> list[Finding]:
    """Evaluate SAST/crypto/config patterns on a single non-Python line."""
    findings = [
        _sec_finding(rule_id, sev, title, f"{msg} en '{rel_path}:{idx}'.", (rel_path, idx))
        for rule_id, pat, sev, title, msg in NON_PYTHON_LINE_RULES
        if pat.search(line)
    ]
    if "Math.random()" in line and SENSITIVE_RANDOM_LINE_RE.search(line):
        findings.append(_sec_finding("SEC-003", Severity.MEDIUM, "Aleatoriedad insegura (`Math.random()`)", f"`Math.random()` en contexto sensible en '{rel_path}:{idx}'.", (rel_path, idx)))
    return findings


def scan_non_python_sast(scanned: ScannedFile) -> list[Finding]:
    """Run SAST/crypto/config rules on JS/TS, generic source files, and config files."""
    findings: list[Finding] = []
    for idx, line in enumerate(scanned.lines, start=1):
        findings.extend(_check_non_python_line(scanned.rel_path, idx, line))
    return findings


def _check_requirements_txt(cfg: ScannedFile) -> list[Finding]:
    """Find unpinned Python requirements lines."""
    ops = ("==", ">=", "<=", "~=", "<", ">")
    return [
        _sec_finding(
            "SEC-004",
            Severity.LOW,
            "Dependencia sin versión fijada en requirements.txt",
            f"El paquete '{raw.strip()}' no especifica restricción de versión.",
            (cfg.rel_path, idx),
        )
        for idx, raw in enumerate(cfg.lines, start=1)
        if raw.strip() and not raw.strip().startswith(("#", "-r", "--")) and not any(op in raw for op in ops)
    ]


def _check_package_json(cfg: ScannedFile) -> list[Finding]:
    """Find `*` or `latest` dependencies in `package.json`."""
    try:
        parsed = json.loads(cfg.content)
    except json.JSONDecodeError:
        return []
    findings: list[Finding] = []
    for section in ("dependencies", "devDependencies"):
        deps = parsed.get(section, {})
        if not isinstance(deps, dict):
            continue
        for pkg, ver in deps.items():
            if str(ver).strip() in ("*", "latest", ""):
                findings.append(
                    _sec_finding(
                        "SEC-004",
                        Severity.LOW,
                        "Dependencia sin versión fijada en package.json",
                        f"'{pkg}' usa versión '{ver}'.",
                        (cfg.rel_path, 1),
                    )
                )
    return findings


def _check_pyproject_toml(cfg: ScannedFile) -> list[Finding]:
    """Find dependencies without version constraints in `pyproject.toml`."""
    try:
        parsed = tomllib.loads(cfg.content)
    except tomllib.TOMLDecodeError:
        return []
    deps = parsed.get("project", {}).get("dependencies", [])
    if not isinstance(deps, list):
        return []
    ops = ("==", ">=", "<=", "~=", "<", ">", "@")
    return [
        _sec_finding(
            "SEC-004",
            Severity.LOW,
            "Dependencia sin versión fijada en pyproject.toml",
            f"La dependencia '{str(dep).strip()}' no tiene restricción de versión.",
            (cfg.rel_path, 1),
        )
        for dep in deps
        if str(dep).strip() and not any(op in str(dep) for op in ops)
    ]


VULNERABLE_PACKAGES: dict[str, tuple[int, int, int]] = {
    "pyyaml": (5, 4, 0),
    "urllib3": (1, 26, 19),
    "requests": (2, 32, 0),
    "jinja2": (3, 1, 4),
    "cryptography": (42, 0, 0),
    "pillow": (10, 3, 0),
    "django": (4, 2, 14),
    "flask": (2, 3, 2),
    "lodash": (4, 17, 21),
    "axios": (1, 6, 0),
}
PINNED_REQ_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(?:==|~=)\s*([0-9]+(?:\.[0-9]+){0,2})")
SEMVER_RE = re.compile(r"^\s*(?:==|~=|[\^~])?\s*([0-9]+(?:\.[0-9]+){0,2})")


def _parse_ver_tuple(ver_str: str) -> tuple[int, int, int] | None:
    """Parse `major.minor.patch` into a 3-int tuple."""
    match = SEMVER_RE.match(ver_str)
    if not match:
        return None
    parts = [int(p) for p in match.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def _check_vulnerable_pair(pkg_name: str, ver_str: str, location: tuple[str, int]) -> Finding | None:
    """Return `SEC-005` finding if `pkg_name` is below its patched minimum version."""
    min_safe = VULNERABLE_PACKAGES.get(pkg_name.lower())
    if min_safe is None:
        return None
    parsed = _parse_ver_tuple(ver_str)
    if parsed is None or parsed >= min_safe:
        return None
    safe_str = ".".join(str(x) for x in min_safe)
    return _sec_finding(
        "SEC-005",
        Severity.HIGH,
        f"Dependencia con vulnerabilidad conocida (`{pkg_name}`)",
        f"'{pkg_name}' ({ver_str}) es inferior a la versión parcheada mínima {safe_str}.",
        location,
    )


def _scan_uv_lock_vulnerabilities(cfg: ScannedFile) -> list[Finding]:
    """Check resolved package versions inside `uv.lock`."""
    try:
        parsed = tomllib.loads(cfg.content)
    except tomllib.TOMLDecodeError:
        return []
    packages = parsed.get("package", [])
    if not isinstance(packages, list):
        return []
    findings: list[Finding] = []
    for pkg in packages:
        if not isinstance(pkg, dict):
            continue
        name = str(pkg.get("name", ""))
        ver = str(pkg.get("version", ""))
        finding = _check_vulnerable_pair(name, ver, (cfg.rel_path, 1))
        if finding is not None:
            findings.append(finding)
    return findings


def _scan_requirements_vulns(cfg: ScannedFile) -> list[Finding]:
    """Check pinned dependencies in `requirements.txt` against `VULNERABLE_PACKAGES`."""
    findings: list[Finding] = []
    for idx, raw in enumerate(cfg.lines, start=1):
        match = PINNED_REQ_RE.match(raw)
        if not match:
            continue
        hit = _check_vulnerable_pair(match.group(1), match.group(2), (cfg.rel_path, idx))
        if hit is not None:
            findings.append(hit)
    return findings


def _collect_pkg_json_section_vulns(deps: object, rel_path: str) -> list[Finding]:
    """Check one `dependencies`/`devDependencies` mapping in `package.json`."""
    if not isinstance(deps, dict):
        return []
    findings: list[Finding] = []
    for pkg, ver in deps.items():
        ver_str = str(ver).strip()
        if not (ver_str.startswith(("==", "^", "~")) or ver_str[:1].isdigit()):
            continue
        hit = _check_vulnerable_pair(pkg, ver_str, (rel_path, 1))
        if hit is not None:
            findings.append(hit)
    return findings


def _scan_package_json_vulns(cfg: ScannedFile) -> list[Finding]:
    """Check JS dependency versions in `package.json` against `VULNERABLE_PACKAGES`."""
    try:
        parsed = json.loads(cfg.content)
    except json.JSONDecodeError:
        return []
    findings: list[Finding] = []
    for section in ("dependencies", "devDependencies"):
        findings.extend(_collect_pkg_json_section_vulns(parsed.get(section), cfg.rel_path))
    return findings


def _scan_pyproject_vulns(cfg: ScannedFile) -> list[Finding]:
    """Check `[project].dependencies` bounds in `pyproject.toml`."""
    try:
        deps = tomllib.loads(cfg.content).get("project", {}).get("dependencies", [])
    except tomllib.TOMLDecodeError:
        return []
    if not isinstance(deps, list):
        return []
    findings: list[Finding] = []
    for dep in deps:
        match = PINNED_REQ_RE.match(str(dep))
        if not match:
            continue
        hit = _check_vulnerable_pair(match.group(1), match.group(2), (cfg.rel_path, 1))
        if hit is not None:
            findings.append(hit)
    return findings


_VULN_SCANNERS = {
    "uv.lock": _scan_uv_lock_vulnerabilities,
    "requirements.txt": _scan_requirements_vulns,
    "package.json": _scan_package_json_vulns,
    "pyproject.toml": _scan_pyproject_vulns,
}


def scan_vulnerable_dependencies(cfg: ScannedFile) -> list[Finding]:
    """Detect known vulnerable dependency versions (`SEC-005`) in manifests and lockfiles."""
    scanner = _VULN_SCANNERS.get(Path(cfg.rel_path).name.lower())
    return scanner(cfg) if scanner is not None else []


def scan_unpinned_dependencies(cfg: ScannedFile) -> list[Finding]:
    """Detect unpinned dependencies (`*`, `latest`, or missing bounds) in manifests."""
    name = Path(cfg.rel_path).name.lower()
    if name == "requirements.txt":
        return _check_requirements_txt(cfg)
    if name == "package.json":
        return _check_package_json(cfg)
    if name == "pyproject.toml":
        return _check_pyproject_toml(cfg)
    return []
