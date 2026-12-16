# Comandos CLI

[← Volver al README](../README.md)

`qeval check` (verificación diferencial para agentes) tiene su propia página: [qeval-check.md](qeval-check.md).

## `qeval scan [PATH]`

Ejecuta la evaluación completa sobre `PATH` (por defecto `.`):

```bash
# Reporte visual en terminal
uv run qeval scan .

# Ver todos los hallazgos (incluyendo LOW e INFO)
uv run qeval scan . -v

# Analizar otro repositorio y exportar reporte en JSON o Markdown
uv run qeval scan /ruta/al/repo --format json -o report.json
uv run qeval scan /ruta/al/repo --format markdown -o REPORT.md

# Evaluar solo un subconjunto de pilares con umbral mínimo personalizado
uv run qeval scan . --pillars complexity,security --fail-under 80

# Usar reporte de cobertura explícito o ejecutar la suite de tests antes de evaluar
uv run qeval scan . --coverage-file coverage.xml
uv run qeval scan . --run-tests

# Activar consulta de CVEs/GHSAs en tiempo real contra OSV.dev (con caché local 24h)
uv run qeval scan . --live-vulns

# Activar análisis semántico opcional con Gemini (requiere GEMINI_API_KEY)
uv run qeval scan . --ai --ai-model gemini-4-hydrogen

# ... o con Claude (`uv sync --extra claude`; credenciales: `ant auth login` o ANTHROPIC_API_KEY)
uv run qeval scan . --ai --ai-provider claude
uv run qeval scan . --ai --ai-model claude-sonnet-5-5   # un modelo claude-* ya selecciona Claude
```

| Flag | Corto | Default | Descripción |
| :--- | :---: | :--- | :--- |
| `--config` | `-c` | `.qeval.toml` | Ruta a archivo de configuración personalizado |
| `--format` | `-f` | `terminal` | Formato de salida: `terminal`, `json`, `markdown` |
| `--output` | `-o` | `None` | Ruta donde guardar el reporte generado |
| `--pillars` | `-p` | todos | Lista separada por comas (`maintainability,complexity,tests,security`) |
| `--fail-under` | — | `65.0` | Score global mínimo para superar el Quality Gate |
| `--coverage-file` | — | auto | Ruta explícita a `coverage.xml`, `lcov.info` o `coverage.json` |
| `--run-tests` | — | `False` | Ejecuta el runner (`uv run pytest`, `pytest`, `npm test` o `[tests] command`) para generar cobertura; se detiene pasados `[tests] timeout_seconds` (600 s) |
| `--ai` | — | `False` | Activa el análisis semántico opcional (Gemini o Claude) |
| `--ai-provider` | — | `gemini` | Proveedor para `--ai`: `gemini` o `claude` (también `[ai] provider`) |
| `--ai-model` | — | `gemini-4-hydrogen` / `claude-opus-5-5` | Modelo para `--ai`, por defecto el del proveedor. Un modelo `claude-*` selecciona Claude; los modelos Gemini legacy se actualizan automáticamente |
| `--live-vulns` | — | `False` | Consulta vulnerabilidades CVE/GHSA/RUSTSEC en tiempo real vía OSV.dev con caché local de 24h |
| `--verbose` | `-v` | `False` | Muestra también hallazgos `LOW` e `INFO` en terminal |
| `--no-gate` | — | `False` | Devuelve siempre código `0` aunque falle el Quality Gate |
| `--strict-tools` | — | `False` | Devuelve código `3` si falla `--run-tests` o `--ai` |

## Otros subcomandos

```bash
# Generar un archivo `.qeval.toml` inicial adaptado al proyecto
uv run qeval init .

# Listar el catálogo completo de reglas (soporta --pillar y --format json)
uv run qeval rules
uv run qeval rules --pillar complexity --format json

# Explicar la fórmula y ejemplos Bad/Good de una regla concreta
uv run qeval explain OVER-001
```

## Progreso

En una terminal interactiva, `scan` y `check` escriben en stderr una línea por etapa (`· Evaluando complexity…`, `· Ejecutando tests: …`), para que un proyecto grande no parezca colgado. Si stderr no es una terminal (CI, tuberías, `--hook`), no se escribe nada y la salida queda igual que antes.

## Códigos de Salida (CI/CD)

| Código | Significado |
| :---: | :--- |
| `0` | Quality Gate **PASSED** (o `--no-gate` activo) |
| `1` | Quality Gate **FAILED** (`global_score < fail_under`, pilar por debajo de su mínimo o *Hard Blocker*: `CRITICAL` en `SEC-001`/`SEC-002`, cualquier `CRITICAL` con `fail_on_any_critical`, o una regla de `blocking_rules` con severidad `HIGH` o superior) |
| `2` | Error de CLI, ruta inexistente o `.qeval.toml` inválido |
| `3` | Error de herramienta externa (`--run-tests` o `--ai`) con `--strict-tools` activo |
