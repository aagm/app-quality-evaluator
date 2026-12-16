"""Configuration loading, validation, and `.qeval.toml` generation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from typing import Any


class ConfigError(ValueError):
    """Raised when configuration file syntax or values are invalid."""


VALID_PILLARS: tuple[str, ...] = ("maintainability", "complexity", "tests", "security")
DEFAULT_AI_MODEL = "gemini-4-hydrogen"
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
AI_PROVIDERS: tuple[str, ...] = ("gemini", "claude")
DEPRECATED_MODEL_PREFIXES: tuple[str, ...] = ("gemini-2.5", "gemini-2.0", "gemini-1.5")


@dataclass
class MaintainabilityThresholds:
    """Thresholds governing maintainability rules."""

    max_file_sloc: int = 400
    critical_file_sloc: int = 800
    max_function_sloc: int = 50
    critical_function_sloc: int = 100
    max_duplication_pct: float = 5.0
    critical_duplication_pct: float = 15.0
    min_typing_pct: float = 80.0
    min_docstring_pct: float = 60.0


@dataclass
class ComplexityThresholds:
    """Thresholds governing complexity, coupling, and over-engineering rules."""

    max_cyclomatic: int = 10
    high_cyclomatic: int = 20
    critical_cyclomatic: int = 35
    max_cognitive: int = 15
    high_cognitive: int = 25
    max_nesting_depth: int = 3
    high_nesting_depth: int = 5
    max_params: int = 5
    high_params: int = 7
    max_afferent_efferent_hub: int = 12
    min_hub_ca: int = 5
    max_inheritance_depth: int = 3
    max_lcom: int = 1
    max_micro_file_ratio: float = 0.30
    max_deps_per_kloc: float = 15.0


@dataclass
class TestsThresholds:
    """Thresholds governing test coverage and test quality rules."""

    min_line_coverage: float = 80.0
    low_line_coverage: float = 50.0
    min_test_to_code_ratio: float = 0.5
    max_skipped_ratio: float = 0.10
    max_mocks_per_test: int = 5
    coverage_paths: list[str] = field(
        default_factory=lambda: [
            "coverage.xml",
            "lcov.info",
            "coverage/lcov.info",
            "coverage.json",
            "coverage/coverage-summary.json",
        ]
    )


DEFAULT_TEST_TIMEOUT_SECONDS = 600


@dataclass
class TestRunConfig:
    """How `--run-tests` runs the project's tests: `[tests]` section."""

    __test__ = False  # not a pytest test class despite the name

    command: list[str] | None = None  # None: detect (uv/pytest or `npm test`)
    timeout_seconds: int = DEFAULT_TEST_TIMEOUT_SECONDS


@dataclass
class QualityGateConfig:
    """Pass/fail quality gate rules."""

    fail_under: float = 65.0
    fail_on_critical_security: bool = True
    fail_on_any_critical: bool = True
    blocking_rules: list[str] = field(default_factory=lambda: ["AGENT-001", "AGENT-002", "AGENT-003"])
    min_pillar_scores: dict[str, float] = field(default_factory=dict)
    min_diff_coverage: float = 80.0
    require_diff_coverage: bool = False


@dataclass
class AIConfig:
    """Configuration for the optional semantic analysis (`provider`: gemini or claude)."""

    enabled: bool = False
    provider: str = "gemini"
    model: str = DEFAULT_AI_MODEL
    max_hotspots: int = 10


@dataclass
class QEvalConfig:
    """Complete resolved configuration for a `qeval` run."""

    project_name: str = "app"
    project_type: str = "application"
    languages: list[str] = field(default_factory=lambda: ["auto"])
    exclude: list[str] = field(default_factory=list)
    skip_generated: bool = True
    ignore_rules: set[str] = field(default_factory=set)
    forbidden_imports: list[dict[str, str]] = field(default_factory=list)
    weights: dict[str, float] = field(
        default_factory=lambda: {
            "maintainability": 0.25,
            "complexity": 0.30,
            "tests": 0.20,
            "security": 0.25,
        }
    )
    quality_gate: QualityGateConfig = field(default_factory=QualityGateConfig)
    maintainability: MaintainabilityThresholds = field(default_factory=MaintainabilityThresholds)
    complexity: ComplexityThresholds = field(default_factory=ComplexityThresholds)
    tests: TestsThresholds = field(default_factory=TestsThresholds)
    ai: AIConfig = field(default_factory=AIConfig)
    test_run: TestRunConfig = field(default_factory=TestRunConfig)


def normalize_ai_model(model: str) -> tuple[str, str | None]:
    """Replace deprecated Gemini model strings with `gemini-4-hydrogen`."""
    cleaned = model.strip()
    if any(cleaned.startswith(prefix) for prefix in DEPRECATED_MODEL_PREFIXES):
        notice = (
            f"El modelo '{cleaned}' está deprecado; se sustituye automáticamente por "
            f"'{DEFAULT_AI_MODEL}'."
        )
        return DEFAULT_AI_MODEL, notice
    return cleaned or DEFAULT_AI_MODEL, None


def resolve_ai_settings(provider: str | None, model: str | None) -> tuple[str, str, str | None]:
    """Resolve `(provider, model, notice)`: a `claude-*` model selects Claude; each provider has its default model."""
    chosen = (provider or "gemini").strip().lower()
    if chosen not in AI_PROVIDERS:
        raise ConfigError(f"Proveedor de IA desconocido: '{provider}' (usa {' o '.join(AI_PROVIDERS)}).")
    cleaned = (model or "").strip()
    if cleaned.startswith("claude-"):
        return "claude", cleaned, None
    if chosen == "claude":
        notice = None
        if cleaned and cleaned != DEFAULT_AI_MODEL:
            notice = f"El modelo '{cleaned}' no es de Claude; se usa '{DEFAULT_CLAUDE_MODEL}'."
        return "claude", DEFAULT_CLAUDE_MODEL, notice
    gemini_model, notice = normalize_ai_model(cleaned or DEFAULT_AI_MODEL)
    return "gemini", gemini_model, notice


def _apply_section_fields(target: Any, data: dict[str, Any]) -> None:
    """Populate dataclass attributes from matching dictionary keys."""
    for key, value in data.items():
        if hasattr(target, key):
            setattr(target, key, value)


def _validate_weights(weights: dict[str, float]) -> None:
    """Verify configured pillar weights are valid and sum to 1.0."""
    for pillar, value in weights.items():
        if pillar not in VALID_PILLARS:
            raise ConfigError(f"Pilar desconocido en [weights]: '{pillar}'.")
        if value < 0:
            raise ConfigError(f"Peso negativo inválido para '{pillar}': {value}.")
    total = sum(weights.values())
    if abs(total - 1.0) > 0.02:
        raise ConfigError(f"Los pesos en [weights] deben sumar 1.0 (suma actual: {total:.3f}).")


def _apply_scan_and_arch(cfg: QEvalConfig, raw: dict[str, Any]) -> None:
    """Apply `[scan]` and `[architecture].forbidden_imports` sections onto `cfg`."""
    scan = raw.get("scan", {})
    if "exclude" in scan:
        cfg.exclude = [str(pattern) for pattern in scan["exclude"]]
    if "skip_generated" in scan:
        if not isinstance(scan["skip_generated"], bool):
            raise ConfigError("`scan.skip_generated` debe ser true o false.")
        cfg.skip_generated = scan["skip_generated"]
    if "ignore_rules" in scan:
        cfg.ignore_rules = {str(rule).upper() for rule in scan["ignore_rules"]}

    forbidden = raw.get("architecture", {}).get("forbidden_imports", [])
    if not isinstance(forbidden, list):
        return
    cfg.forbidden_imports = [
        {"from_pattern": str(item["from_pattern"]), "to_pattern": str(item["to_pattern"])}
        for item in forbidden
        if isinstance(item, dict) and "from_pattern" in item and "to_pattern" in item
    ]


def _apply_project_and_scan(cfg: QEvalConfig, raw: dict[str, Any]) -> None:
    """Apply `[project]`, `[scan]`, and `[architecture]` TOML sections onto `cfg`."""
    project = raw.get("project", {})
    if "name" in project:
        cfg.project_name = str(project["name"])
    if "type" in project:
        project_type = str(project["type"])
        if project_type not in ("application", "library"):
            raise ConfigError("`project.type` debe ser 'application' o 'library'.")
        cfg.project_type = project_type
    if "languages" in project:
        cfg.languages = [str(lang) for lang in project["languages"]]
    _apply_scan_and_arch(cfg, raw)


def _apply_weights_and_gate(cfg: QEvalConfig, raw: dict[str, Any]) -> None:
    """Apply `[weights]` and `[quality_gate]` TOML sections onto `cfg`."""
    if "weights" in raw:
        updated = dict(cfg.weights)
        for key, value in raw["weights"].items():
            updated[str(key)] = float(value)
        _validate_weights(updated)
        cfg.weights = updated

    gate = raw.get("quality_gate", {})
    for key, convert in _GATE_FIELDS.items():
        if key in gate:
            setattr(cfg.quality_gate, key, convert(gate[key]))


_GATE_FIELDS: dict[str, Any] = {
    "fail_under": float,
    "fail_on_critical_security": bool,
    "fail_on_any_critical": bool,
    "blocking_rules": lambda rules: [str(rule).upper() for rule in rules],
    "min_pillar_scores": lambda scores: {str(k): float(v) for k, v in scores.items()},
    "min_diff_coverage": float,
    "require_diff_coverage": bool,
}


def _apply_test_run(cfg: QEvalConfig, raw: dict[str, Any]) -> None:
    """Apply the `[tests]` section (`command`, `timeout_seconds`) onto `cfg`."""
    section = raw.get("tests", {})
    if "command" in section:
        command = section["command"]
        if isinstance(command, str):
            command = command.split()
        if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
            raise ConfigError("`tests.command` debe ser una lista de cadenas no vacía, p. ej. [\"pnpm\", \"--filter\", \"api\", \"test\"].")
        cfg.test_run.command = list(command)
    if "timeout_seconds" in section:
        timeout = section["timeout_seconds"]
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ConfigError("`tests.timeout_seconds` debe ser un número positivo de segundos.")
        cfg.test_run.timeout_seconds = int(timeout)


def load_config(root_path: Path, config_path: Path | None = None) -> QEvalConfig:
    """Load configuration from `.qeval.toml` if present, merged with defaults."""
    cfg = QEvalConfig(project_name=root_path.resolve().name or "app")
    resolved_path = config_path or (root_path / ".qeval.toml")

    if config_path is not None and not resolved_path.exists():
        raise ConfigError(f"Archivo de configuración no encontrado: {resolved_path}")
    if not resolved_path.exists():
        return cfg

    try:
        raw = tomllib.loads(resolved_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Error leyendo '{resolved_path}': {exc}") from exc

    _apply_project_and_scan(cfg, raw)
    _apply_weights_and_gate(cfg, raw)
    _apply_test_run(cfg, raw)

    thresholds = raw.get("thresholds", {})
    _apply_section_fields(cfg.maintainability, thresholds.get("maintainability", {}))
    _apply_section_fields(cfg.complexity, thresholds.get("complexity", {}))
    _apply_section_fields(cfg.tests, thresholds.get("tests", {}))

    if "ai" in raw:
        _apply_section_fields(cfg.ai, raw["ai"])
        cfg.ai.provider, cfg.ai.model, _ = resolve_ai_settings(cfg.ai.provider, cfg.ai.model)

    return cfg


def generate_default_config_toml(root_path: Path, languages: list[str]) -> str:
    """Build an initial `.qeval.toml` template tailored to the target project."""
    project_name = root_path.resolve().name or "mi-aplicacion"
    lang_list = languages if languages else ["auto"]
    lang_literal = ", ".join(f'"{lang}"' for lang in lang_list)
    return (
        "[project]\n"
        f'name = "{project_name}"\n'
        'type = "application" # "application" | "library"\n'
        f"languages = [{lang_literal}]\n\n"
        "[scan]\n"
        'exclude = ["migrations/**", "*.generated.ts"]\n'
        "skip_generated = true           # omite el código con cabecera de generado (@generated, DO NOT EDIT...)\n"
        "ignore_rules = []\n\n"
        "[weights]\n"
        "maintainability = 0.25\n"
        "complexity = 0.30\n"
        "tests = 0.20\n"
        "security = 0.25\n\n"
        "[quality_gate]\n"
        "fail_under = 65.0\n"
        "fail_on_critical_security = true\n"
        "fail_on_any_critical = true\n"
        'blocking_rules = ["AGENT-001", "AGENT-002", "AGENT-003"]\n'
        "min_diff_coverage = 80.0         # qeval check: cobertura mínima de las líneas cambiadas\n"
        "require_diff_coverage = false    # qeval check: exigir un reporte de cobertura actualizado\n"
        "min_pillar_scores = {}\n\n"
        "[thresholds.maintainability]\n"
        "max_file_sloc = 400\n"
        "max_function_sloc = 50\n"
        "max_duplication_pct = 5.0\n\n"
        "[thresholds.complexity]\n"
        "max_cyclomatic = 10\n"
        "max_cognitive = 15\n"
        "max_nesting_depth = 3\n"
        "max_afferent_efferent_hub = 12\n"
        "max_inheritance_depth = 3\n\n"
        "[thresholds.tests]\n"
        "min_line_coverage = 80.0\n"
        "min_test_to_code_ratio = 0.5\n"
        'coverage_paths = ["coverage.xml", "lcov.info", "coverage/lcov.info", "coverage.json"]\n\n'
        "[tests]\n"
        '# command = ["pnpm", "--filter", "api", "test", "--", "--coverage"]  # --run-tests (por defecto se detecta)\n'
        f"timeout_seconds = {DEFAULT_TEST_TIMEOUT_SECONDS}  # --run-tests se detiene pasado este tiempo\n\n"
        "[ai]\n"
        "enabled = false\n"
        'provider = "gemini"  # "gemini" | "claude" (un modelo claude-* también selecciona Claude)\n'
        f'model = "{DEFAULT_AI_MODEL}"\n'
        "max_hotspots = 10\n"
    )
