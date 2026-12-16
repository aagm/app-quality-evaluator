# Configuración (`.qeval.toml`) y supresión inline

[← Volver al README](../README.md)

Puedes generar una configuración base con `uv run qeval init .` y ajustarla según tu proyecto:

```toml
[project]
name = "mi-aplicacion"
type = "application" # "application" | "library"
languages = ["auto"]

[scan]
exclude = ["migrations/**", "*.generated.ts"]
ignore_rules = []
skip_generated = true          # omite el código con cabecera de generado (@generated, DO NOT EDIT...)

[weights]
maintainability = 0.25
complexity = 0.30
tests = 0.20
security = 0.25

[quality_gate]
fail_under = 65.0
fail_on_critical_security = true
min_pillar_scores = {}
fail_on_any_critical = true                               # v0.4.0
blocking_rules = ["AGENT-001", "AGENT-002", "AGENT-003"]  # v0.4.0: HIGH+ bloquea el gate
min_diff_coverage = 80.0                                  # v0.4.0: qeval check, cobertura de líneas cambiadas
require_diff_coverage = false                             # v0.4.0: exigir reporte reciente (o --run-tests)

[thresholds.maintainability]
max_file_sloc = 400
max_function_sloc = 50
max_duplication_pct = 5.0

[thresholds.complexity]
max_cyclomatic = 10
max_cognitive = 15
max_nesting_depth = 3
max_lcom = 1
max_afferent_efferent_hub = 12
max_inheritance_depth = 3

# Reglas opcionales de fronteras entre capas (ARCH-003)
# [[architecture.forbidden_imports]]
# from_pattern = "services/*.py"
# to_pattern = "infra/*.py"

[thresholds.tests]
min_line_coverage = 80.0
min_test_to_code_ratio = 0.5
coverage_paths = ["coverage.xml", "lcov.info", "coverage/lcov.info", "coverage.json"]

[tests]
# command = ["pnpm", "--filter", "api", "test", "--", "--coverage"]  # runner de --run-tests (por defecto se detecta)
timeout_seconds = 600          # --run-tests se detiene (con todos sus subprocesos) pasado este tiempo

[ai]
enabled = false
provider = "gemini"            # "gemini" | "claude"
model = "gemini-4-hydrogen"    # con provider = "claude" se usa claude-opus-5-5 si no indicas un modelo claude-*
max_hotspots = 10
```

**Análisis semántico con Claude.** Con `provider = "claude"` (o `--ai-provider claude`), `qeval` usa el SDK oficial `anthropic` (`uv sync --extra claude`) y toma las credenciales de `ant auth login` o de `ANTHROPIC_API_KEY`. Pide la respuesta como JSON validado contra un esquema (`output_config.format`) con `effort: "high"`. Para los modelos que lo admiten (Opus 5.5, Opus 5, Sonnet 5.5, Fable 5.1/5.2) activa el *fallback* del servidor (`fallbacks: "default"`): si Claude declina la petición, la API la repite con el modelo alternativo que recomienda Anthropic. Se envía el mismo resumen estructural compacto que con Gemini, nunca el repositorio entero.

**Código generado (`skip_generated`).** Por defecto, qeval no analiza los archivos de código y tests cuya cabecera dice que son generados: un comentario en las 15 primeras líneas con `@generated`, `DO NOT EDIT`, `DO NOT MODIFY`, `auto-generated` o `automatically generated` (por ejemplo, los tipos y rutas de Payload, protoc, OpenAPI o `// Code generated ... DO NOT EDIT.` de Go). El informe indica cuántos ha omitido. Las migraciones de Payload o Django no llevan esa cabecera: exclúyelas con `exclude` o `.qevalignore` si no quieres medirlas.

**Tests en monorepos (`[tests]`).** `--run-tests` detecta el runner (`uv run pytest`, `pytest` o `npm test -- --coverage`). En un monorepo, `npm test` suele lanzar todas las suites del workspace, e2e incluidas, que pueden quedarse esperando servidores o bases de datos. Usa `command` para ejecutar solo los tests unitarios con cobertura; acepta una lista (`["pnpm", "--filter", "api", "test"]`) o una cadena que se divide por espacios (sin comillas ni tuberías de shell). Los tests se ejecutan sin stdin y con `CI=1` (Vitest y Jest no entran en modo *watch*), y se detienen pasados `timeout_seconds` (600 por defecto). `qeval check` usa el `[tests]` de la base, igual que el resto de la configuración, salvo con `--trust-head-config`.

Para silenciar un falso positivo puntual en la línea actual o en la línea inmediatamente siguiente:

```python
API_TOKEN = "placeholder_for_docs"  # qeval:ignore SEC-001 -- ejemplo documentado
```

```typescript
element.innerHTML = safeStaticHtml; // qeval:ignore SEC-002
```
