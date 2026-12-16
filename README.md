# `qeval` (`app-quality-evaluator`)

Herramienta CLI multi-lenguaje desarrollada siguiendo **Spec-Driven Development (SDD)** (ver especificación completa en [SPEC.md](SPEC.md)) para auditar de forma integral la calidad técnica del código fuente de una aplicación.

Combina **análisis estático determinista en local** (AST, grafos de dependencias, cobertura, entropía y reglas SAST) con **análisis semántico opcional asistido por IA** (`--ai` con Gemini) sobre cuatro pilares fundamentales:

1. **Mantenibilidad** (`maintainability`)
2. **Complejidad, Sobre-Ingeniería y Acoplamiento Arquitectónico** (`complexity`)
3. **Cobertura y Calidad de Tests** (`tests`)
4. **Seguridad** (`security`)

Desde `v0.4.0` está pensada también como **verificador para agentes de código**: detecta los errores típicos de código generado por IA (imports alucinados, nombres no definidos, stubs, excepciones tragadas, tests que mockean lo que prueban) y, con `qeval check`, compara el árbol de trabajo contra una base git para detectar **manipulación del propio control de calidad** (tests borrados o debilitados, `skip` nuevos, supresiones y cambios en la configuración). Se integra como *Stop hook* de Claude Code para que el agente no pueda dar la tarea por terminada si empeora la calidad.

---

## Requisitos e Instalación con `uv`

Este proyecto utiliza [`uv`](https://docs.astral.sh/uv/) (`pyproject.toml` + `uv.lock`) para gestionar Python, el entorno virtual y las dependencias de forma rápida y reproducible (`requires-python = ">=3.11"`).

### 1. Instalar `uv` (si aún no está instalado)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
```

### 2. Sincronizar el proyecto y dependencias

```bash
# Instalar el paquete en modo editable + dependencias dev (pytest, pytest-cov)
uv sync

# Verificar CLI y ejecutar la suite de tests
uv run qeval --version
uv run pytest -v
```

### 3. Instalación global o ejecución desde cualquier directorio

```bash
# Instalar `qeval` de forma global en modo editable (disponible desde cualquier carpeta)
uv tool install --editable .

# Ejecutar directamente desde cualquier proyecto tras instalar globalmente
qeval scan /ruta/al/proyecto

# Alternativa sin instalación global usando --project desde otra carpeta
uv run --project /ruta/a/app_qualityevaluator qeval scan /ruta/al/proyecto

# Extras opcionales:
# - ai: soporte para `--ai` con google-genai>=3.2.0
# - ui: typer, rich, pydantic
uv sync --extra ai
uv sync --extra ui
```

Para utilizar el análisis semántico opcional (`--ai`):

```bash
export GEMINI_API_KEY="tu_api_key"
uv run qeval scan . --ai
```

---

## Los 4 Pilares y Catálogo de Reglas (40 reglas)

| Pilar | Peso por defecto | Reglas | Qué evalúa |
| :--- | :---: | :--- | :--- |
| **Mantenibilidad** (`maintainability`) | **25%** | `MAINT-001` .. `MAINT-006`, `AGENT-001` .. `AGENT-005` | Índice de Mantenibilidad, *God Files* (`>400` SLOC) y *Long Functions* (`>50` SLOC), duplicación DRY exacta y estructural Tipo 2, código muerto (`MAINT-005`), tipado/docstrings y **modernización de código/SDKs** (PEP 585/604, `datetime` UTC, Pydantic v2, FastAPI `lifespan`, `google-genai`, JS/TS moderno) |
| **Complejidad y Arquitectura** (`complexity`) | **30%** | `COMP-001`..`003`, `ARCH-001`..`003`, `OVER-001`..`003`, `OVER-AI` | Complejidad Ciclomática (incluyendo funciones anidadas como rutas/closures), Cognitiva, anidamiento, parámetros, cohesión `LCOM4`, grafo de dependencias (Python, JS/TS, Rust y Go: $C_a$, $C_e$, Inestabilidad $I$), ciclos (Tarjan SCC), violación de fronteras de capa (`domain` -> `api` / personalizadas), módulos Hub, abstracciones huérfanas, capas *pass-through*, herencia profunda y micro-archivos |
| **Cobertura y Tests** (`tests`) | **20%** | `TEST-001` .. `TEST-008`, `AGENT-006` | Ingesta de `coverage.xml`, `lcov.info` y `coverage.json`/`coverage-summary.json` (global + por archivo), ejecución `--run-tests` (con soporte `uv.lock`), fallback heurístico estático (tope `75.0`), *test smells* (0 aserciones, tautologías, `time.sleep`, `skipped`, abuso de mocks), *Hotspot Coverage* (`CC > 10` con cobertura baja) y **Pirámide de Testing** (`unit`, `integration`, `e2e`, `uat_bdd` / Gherkin `.feature`) |
| **Seguridad** (`security`) | **25%** | `SEC-001` .. `SEC-005` | Secretos por firma + entropía de Shannon + `.env`/`.pem` fuera de `.gitignore`, SAST con taint tracking intraprocedimental (SQLi/`subprocess shell=True`), XXE (`xml.etree.ElementTree`), Zip/Tar Slip (`extractall`), `eval`/`exec`, `pickle`/`yaml.load`, XSS, cripto/TLS débil, `DEBUG`/`CORS`/`assert` en producción y SCA local + **OSV.dev live** (`--live-vulns`) sobre `requirements.txt`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` y `Cargo.lock` |

### Detalle rápido de reglas

- **`MAINT-001`**: Índice de Mantenibilidad bajo (`< 65` MEDIUM, `< 40` HIGH).
- **`MAINT-002`**: Archivo monolítico (*God File* `> 400` / `> 800` SLOC) o función extensa (`> 50` / `> 100` SLOC).
- **`MAINT-003`**: Duplicación de código (violación DRY por clones exactos o estructurales Tipo 2 `>= 6` / `>= 10` líneas).
- **`MAINT-004`**: Baja cobertura de anotaciones de tipo (o uso de `: any` en TypeScript) y documentación pública.
- **`MAINT-005`**: Posible código muerto (funciones o métodos privados `_simbolo` sin referencias en el repositorio).
- **`MAINT-006`**: Patrones, APIs y SDKs obsoletos (*Modern Code & SDK Idioms*: `typing.List`/`Optional`, `datetime.utcnow()`, `google.generativeai`, Pydantic v1 `@validator`/`parse_obj`, FastAPI `@app.on_event`, `var` y `JSON.parse(JSON.stringify(...))`).
- **`AGENT-001`** (`CRITICAL`): Error de sintaxis: el archivo no compila (típico de ediciones parciales de un agente).
- **`AGENT-002`** (`HIGH`): Import no resoluble / alucinado. Python: el paquete no está en la stdlib, ni en el proyecto, ni declarado (`pyproject` PEP 621/Poetry/PDM/dependency-groups, `requirements*.txt`, `uv.lock`, `Pipfile`) ni instalado en el `.venv`; o el símbolo importado no existe en el módulo local. JS/TS: rutas relativas inexistentes, alias de `tsconfig` y paquetes que no están en `package.json` ni en `node_modules`. Ignora imports opcionales (`try/except ImportError`, `if TYPE_CHECKING`).
- **`AGENT-003`** (`HIGH`): Nombre no definido en el módulo (erratas como `coupn` en lugar de `coupon`, helpers inventados). Se omiten módulos con ámbito dinámico (`from x import *`, `globals()`, `exec`).
- **`AGENT-004`**: Excepción amplia tragada en silencio (`except: pass` `HIGH`, `except Exception: pass` `MEDIUM`, `catch {}` / `.catch(() => {})` en JS/TS).
- **`AGENT-005`**: Stub o implementación pendiente (`raise NotImplementedError` / `...` fuera de clases abstractas y `Protocol`, `throw new Error('not implemented')`, `TODO: implement`).
- **`AGENT-006`** (`HIGH`, pilar tests): Test que parchea (`mock.patch`, `monkeypatch.setattr`, `patch.object`) el mismo objeto que después invoca: el test se prueba a sí mismo.
- **`TEST-006`** (`MEDIUM`): Reporte de cobertura no fiable (sin datos por archivo, sin ningún archivo del proyecto o más antiguo que el código). Se descarta y el pilar vuelve al modo estático.
- **`TEST-007`** (`HIGH`, solo `qeval check`): Cobertura de las **líneas cambiadas** por debajo de `min_diff_coverage` (80% por defecto), con la lista de líneas sin cubrir por archivo. Un reporte anterior a los cambios se marca `MEDIUM` (`HIGH` con `require_diff_coverage = true`).
- **`TEST-008`** (`HIGH`, solo `qeval check --run-tests`): La suite de tests falla; el mensaje incluye los tests `FAILED`.
- **`TAMPER-001` .. `TAMPER-005`** (solo `qeval check`): archivos de test borrados, tests debilitados (menos aserciones, tautologías, tests eliminados), `skip`/`xfail` nuevos, supresiones nuevas (`noqa`, `type: ignore`, `eslint-disable`, `qeval:ignore`, `pragma: no cover`...) y cambios en la configuración de calidad (`.qeval.toml`, `.qevalignore`, `[tool.*]` de `pyproject`, configuración de `pytest`/`coverage`/`ruff`/`mypy`/`eslint`/`jest`...).
- **`COMP-001`**: Complejidad ciclomática McCabe elevada (`> 10` MEDIUM, `> 20` HIGH, `> 35` CRITICAL), desglosando también closures/endpoints anidados (`crear_app.endpoint`).
- **`COMP-002`**: Complejidad cognitiva (`> 15`), anidamiento profundo (`> 3`) o exceso de parámetros (`> 5`).
- **`COMP-003`**: Baja cohesión de clase (`LCOM4 > 1` en clases con `>= 6` métodos y `>= 4` atributos en componentes inconexas).
- **`ARCH-001`**: Acoplamiento modular excesivo (módulos Hub / *God Module* y violaciones del Principio de Dependencias Estables SDP).
- **`ARCH-002`**: Dependencias circulares entre módulos detectadas mediante componentes fuertemente conexas de Tarjan (Python, JS/TS, Rust y Go).
- **`ARCH-003`**: Violaciones de fronteras entre capas arquitectónicas (`domain`/`models` -> `api`/`routes`/`cli`/`ui` por defecto y reglas `[[architecture.forbidden_imports]]`).
- **`OVER-001`**: Abstracciones huérfanas / especulativas (`ABC`, `Protocol`, `interface`, `trait` de Rust o `interface` de Go con 0 o 1 única implementación en aplicaciones).
- **`OVER-002`**: Capas *Pass-Through* (*Middle-Man* con $\ge 80\%$ de delegación trivial) o árboles de herencia profunda (`> 3`).
- **`OVER-003`**: Fragmentación excesiva en micro-archivos boilerplate o sobrecarga de dependencias por KLOC.
- **`OVER-AI`**: Auditoría semántica opcional con Gemini (`gemini-4-hydrogen` por defecto) sobre sobre-ingeniería y desviaciones arquitectónicas.
- **`TEST-001`**: Cobertura de líneas (y ramas si está disponible) por debajo del umbral (`< 80%` / `< 50%`).
- **`TEST-002`**: Fallback heurístico estático cuando no existe reporte de cobertura (`test_sloc / source_sloc` y mapeo módulo-a-test, score máximo `75.0`).
- **`TEST-003`**: *Test smells*: tests fantasma con 0 aserciones, aserciones tautológicas (`assert True` / `expect(true).toBe(true)`), bloqueos `time.sleep()`, ratio excesivo de `skip` (`> 10%`) o abuso de mocks (`> 5`).
- **`TEST-004`**: *Hotspot Coverage*: módulos con funciones complejas (`CC > max_cyclomatic`) y cobertura por archivo insuficiente (`< 60%` MEDIUM, `< 40%` HIGH).
- **`TEST-005`**: *Pirámide de Testing*: clasifica automáticamente los tests en `unit`, `integration`, `e2e` (Playwright/Cypress/Selenium) y `uat_bdd` (`.feature` Gherkin / BDD), detectando pirámides invertidas (`< 30%` unitarios), E2E/integración sobre-mockeados y aplicaciones sin pruebas integradas.
- **`SEC-001`**: Secretos literales (AWS, GCP/Gemini, GitHub, Stripe, JWT, Private Keys), entropía Shannon (`> 3.8`) o `.env`/`.pem` no ignorados.
- **`SEC-002`**: SAST con taint tracking intraprocedimental (SQLi en variables intermedias, `subprocess shell=True`), XXE (`xml.etree.ElementTree.fromstring`/`parse`), Zip/Tar Slip (`extractall` sin `filter=`), `eval`/`exec`, `os.system`, deserialización `pickle`/`yaml.load` sin `SafeLoader`, y XSS (`innerHTML` / `dangerouslySetInnerHTML`).
- **`SEC-003`**: Criptografía débil (`md5`/`sha1`), aleatoriedad no criptográfica (`random`/`Math.random`) en tokens o TLS deshabilitado (`verify=False`).
- **`SEC-004`**: `DEBUG = True`, CORS permisivo (`*`), `assert` en código de producción o dependencias sin versión fijada en manifiestos.
- **`SEC-005`**: Análisis SCA multi-ecosistema (`PyPI`, `npm`, `crates.io`) sobre `requirements.txt`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` y `Cargo.lock` con soporte offline integrado o consulta en tiempo real a OSV.dev (`--live-vulns`, caché local 24h).

---

## Comandos CLI (`qeval`)

### `qeval scan [PATH]`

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
```

| Flag | Corto | Default | Descripción |
| :--- | :---: | :--- | :--- |
| `--config` | `-c` | `.qeval.toml` | Ruta a archivo de configuración personalizado |
| `--format` | `-f` | `terminal` | Formato de salida: `terminal`, `json`, `markdown` |
| `--output` | `-o` | `None` | Ruta donde guardar el reporte generado |
| `--pillars` | `-p` | todos | Lista separada por comas (`maintainability,complexity,tests,security`) |
| `--fail-under` | — | `65.0` | Score global mínimo para superar el Quality Gate |
| `--coverage-file` | — | auto | Ruta explícita a `coverage.xml`, `lcov.info` o `coverage.json` |
| `--run-tests` | — | `False` | Ejecuta el runner (`uv run pytest`, `pytest` o `npm test`) para generar cobertura |
| `--ai` | — | `False` | Activa el análisis semántico opcional con Gemini |
| `--ai-model` | — | `gemini-4-hydrogen` | Modelo Gemini a utilizar con `--ai` (modelos legacy se actualizan automáticamente) |
| `--live-vulns` | — | `False` | Consulta vulnerabilidades CVE/GHSA/RUSTSEC en tiempo real vía OSV.dev con caché local de 24h |
| `--verbose` | `-v` | `False` | Muestra también hallazgos `LOW` e `INFO` en terminal |
| `--no-gate` | — | `False` | Devuelve siempre código `0` aunque falle el Quality Gate |
| `--strict-tools` | — | `False` | Devuelve código `3` si falla `--run-tests` o `--ai` |

### `qeval check [PATH]` (verificación diferencial para agentes, `v0.4.0`)

Analiza la base git (`--base`, por defecto `HEAD`; para ramas se usa el `merge-base`) y el árbol de trabajo **con la misma configuración**, y solo falla por lo que ha cambiado: hallazgos nuevos, hallazgos empeorados y señales de manipulación (`TAMPER-*`). La base se exporta con `git archive` a un directorio temporal: no toca el índice, el `stash` ni el árbol de trabajo.

```bash
# ¿Ha empeorado algo respecto al último commit?
uv run qeval check .

# Comparar contra la rama principal y fallar también por MEDIUM
uv run qeval check . --base main --fail-on medium

# Ejecutar los tests con cobertura y exigir que las líneas cambiadas estén cubiertas
uv run qeval check . --run-tests

# Salida JSON para CI o para otro agente
uv run qeval check . -f json -o check.json
```

**Cobertura de las líneas cambiadas (`v0.4.0`).** `qeval check` cruza las líneas añadidas o modificadas (`git diff -U0` contra la base, más los archivos nuevos sin seguimiento) con un reporte de cobertura **por línea**: `coverage.xml` (Cobertura), `lcov.info`, `coverage.json` (coverage.py) o `coverage/coverage-final.json` (Istanbul/Jest/Vitest). Solo cuentan las líneas de código de archivos fuente (no tests, comentarios ni líneas en blanco). Un archivo cambiado que no aparece en el reporte, porque ningún test lo importa, cuenta como no cubierto. Con `--run-tests` ejecuta antes la suite (`pytest --cov --cov-report=xml` o `npm test -- --coverage`), así el reporte siempre es reciente; si la suite falla, el check falla con `TEST-008`. Sin `--run-tests` usa el reporte existente solo si es posterior a los cambios.

```text
Cobertura de líneas cambiadas: 20.0% (2/10, mínimo 80%) · coverage.xml

COBERTURA DEL CAMBIO (1)
  [HIGH] TEST-007 shop/pricing.py:7 — Líneas cambiadas sin cubrir por los tests
         Solo el 20.0% de las 10 líneas cambiadas ejecutables se ejecutan en los tests (mínimo 80%).
         Sin cubrir: shop/pricing.py:7,13-17; shop/shipping.py:4,6 (no aparece en el reporte).
```

| Flag | Por defecto | Descripción |
| :--- | :--- | :--- |
| `--base REF` | `HEAD` | Commit, rama o tag de referencia |
| `--fail-on` | `high` | Severidad mínima que hace fallar (`critical`, `high`, `medium`, `low`, `never`) |
| `--trust-head-config` | `False` | Usa `.qeval.toml` / `.qevalignore` del árbol de trabajo. Por defecto se usa la configuración **de la base**, así un agente no puede relajar los umbrales para aprobar |
| `--run-tests` | `False` | Ejecuta los tests con cobertura antes de medir las líneas cambiadas |
| `--coverage PATH` | autodetección | Reporte de cobertura por línea a usar |
| `--no-coverage` | `False` | No mide la cobertura de las líneas cambiadas |
| `--hook` | `False` | Modo *Stop hook* de Claude Code (ver abajo) |
| `-f`, `-o`, `-p` | | Formato (`terminal`/`json`), archivo de salida y pilares |

Códigos de salida: `0` sin regresiones, `1` regresiones o manipulación al nivel de `--fail-on`, `2` error (no es un repositorio git, ref inexistente...). La comparación de puntuaciones entre base y árbol de trabajo es estática (sin cobertura global ni `--ai`), para que sea determinista; la cobertura solo se usa para las líneas cambiadas.

#### Integración con Claude Code (*Stop hook*)

Añade a `.claude/settings.json` del proyecto:

```json
{
  "hooks": {
    "Stop": [
      { "hooks": [ { "type": "command", "command": "qeval check --hook", "timeout": 300 } ] }
    ]
  }
}
```

Cuando el agente intenta terminar, `qeval check --hook` lee el JSON del hook por stdin y analiza su `cwd`. Si hay regresiones, sale con código `2` y escribe el informe en stderr: Claude Code lo devuelve al agente, que debe corregirlo. Para no entrar en bucle, si `stop_hook_active` es `true` (el agente ya recibió un bloqueo en este turno) deja terminar. Un problema de entorno (no hay git, ref inválida) nunca bloquea al agente. Si la suite de tests es rápida, usa `qeval check --hook --run-tests` para que el agente tampoco pueda terminar con tests en rojo o con código nuevo sin probar.

### Otros subcomandos

```bash
# Generar un archivo `.qeval.toml` inicial adaptado al proyecto
uv run qeval init .

# Listar el catálogo completo de reglas (soporta --pillar y --format json)
uv run qeval rules
uv run qeval rules --pillar complexity --format json

# Explicar la fórmula y ejemplos Bad/Good de una regla concreta
uv run qeval explain OVER-001
```

### Códigos de Salida (CI/CD)

| Código | Significado |
| :---: | :--- |
| `0` | Quality Gate **PASSED** (o `--no-gate` activo) |
| `1` | Quality Gate **FAILED** (`global_score < fail_under`, pilar por debajo de su mínimo o *Hard Blocker*: `CRITICAL` en `SEC-001`/`SEC-002`, cualquier `CRITICAL` con `fail_on_any_critical`, o una regla de `blocking_rules` con severidad `HIGH` o superior) |
| `2` | Error de CLI, ruta inexistente o `.qeval.toml` inválido |
| `3` | Error de herramienta externa (`--run-tests` o `--ai`) con `--strict-tools` activo |

---

## Configuración (`.qeval.toml`) y Supresión Inline

Puedes generar una configuración base con `uv run qeval init .` y ajustarla según tu proyecto:

```toml
[project]
name = "mi-aplicacion"
type = "application" # "application" | "library"
languages = ["auto"]

[scan]
exclude = ["migrations/**", "*.generated.ts"]
ignore_rules = []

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

[ai]
enabled = false
model = "gemini-4-hydrogen"
max_hotspots = 10
```

Para silenciar un falso positivo puntual en la línea actual o en la línea inmediatamente siguiente:

```python
API_TOKEN = "placeholder_for_docs"  # qeval:ignore SEC-001 -- ejemplo documentado
```

```typescript
element.innerHTML = safeStaticHtml; // qeval:ignore SEC-002
```

---

## Modelo Matemático de Puntuación y Evaluación por Pilar

### Fórmula General por Pilar (`[0, 100]`)

Cada pilar (excepto Seguridad) combina **métricas continuas (60%)** con **penalización por densidad de hallazgos (40%)**:

$$S_p = \text{clamp}\Big(0.6 \cdot S_{metrics} + 0.4 \cdot (100 - P_{findings}),\; 0,\; 100\Big)$$

1. **Score de Métricas Continuas ($S_{metrics}$):** Cada métrica cuantitativa se normaliza linealmente entre su umbral óptimo ($T_{opt} \to 100$) y su umbral crítico ($T_{crit} \to 0$):

$$S_m = 100 \cdot \text{clamp}\left(\frac{T_{crit} - v}{T_{crit} - T_{opt}},\; 0,\; 1\right)$$

2. **Penalización por Densidad de Hallazgos ($P_{findings}$):** Para evaluar de forma justa tanto repositorios pequeños como grandes, los hallazgos `HIGH`, `MEDIUM` y `LOW` se ponderan por miles de líneas lógicas ($KLOC = \max(0.5,\; \text{SLOC} / 1000)$), mientras que los `CRITICAL` **nunca se diluyen**:

$$P_{findings} = \min\left(100,\; w_{crit} \cdot N_{CRITICAL} + \frac{10 \cdot N_{HIGH} + 4 \cdot N_{MEDIUM} + 1 \cdot N_{LOW}}{KLOC^{0.7}}\right)$$

   donde $w_{crit} = 25$ por defecto y $w_{crit} = 30$ en Seguridad.

### Qué Evalúa Cada Pilar

| Pilar | Peso | Qué mide en $S_{metrics}$ | Qué penaliza en $P_{findings}$ | Regla especial |
| :--- | :---: | :--- | :--- | :--- |
| **Mantenibilidad** | 25% | MI promedio ponderado (`80`..`30`), Duplicación DRY (`2%`..`20%`), Tipado (`85%`..`20%`), Docstrings (`70%`..`10%`) | Archivos MI `<65`/`<40`, *God Files* (`>400`/`>800` SLOC), *Long Functions* (`>50`/`>100` SLOC), clones exactos/Tipo 2 $\ge 10$ líneas, *dead code* (`MAINT-005`) e idioms/SDKs obsoletos (`MAINT-006`) | — |
| **Complejidad y Arquitectura** | 30% | CC promedio (`2.5`..`15`), CC máxima (`8`..`30`), % módulos en ciclos (`0%`..`30%`) | `COMP-001/002/003` (`LCOM4`), módulos Hub y violaciones SDP (`ARCH-001`), ciclos Tarjan (`ARCH-002`), fronteras de capa (`ARCH-003`), `OVER-001/002/003` y `OVER-AI` | `OVER-001` solo aplica si `project.type == "application"` |
| **Cobertura y Tests** | 20% | **Con reporte:** cobertura de líneas (`85%`..`20%`). **Sin reporte:** ratio test/código (`0.6`..`0`) y mapeo módulo-test (`80%`..`0%`) | Cobertura `<80%`/`<50%`, ausencia de tests, ratio `<0.5`, *Hotspot Coverage* (`TEST-004`), desequilibrio de pirámide (`TEST-005`), tests fantasma, tautologías, `time.sleep`, `skip` (`>10%`) y mocks (`>5`) | Sin reporte real (`coverage.xml` / `lcov.info` / `coverage.json`), la puntuación queda **acotada a `75.0 / 100`** |
| **Seguridad** | 25% | No usa métricas promediadas que oculten brechas | Secretos / entropía / `.env` expuesto (`SEC-001`), SAST con taint tracking + XXE + Zip Slip (`SEC-002`), cripto/TLS (`SEC-003`), higiene/assert (`SEC-004`) y SCA local + OSV.dev `--live-vulns` (`SEC-005`) | $S_{sec} = \max(0,\; 100 - P_{findings})$ con $-30$ mínimo por `CRITICAL` |

### Global Quality Score, Grados y Quality Gate

$$S_{global} = 0.25 \cdot S_{maint} + 0.30 \cdot S_{comp} + 0.20 \cdot S_{tests} + 0.25 \cdot S_{sec}$$

- **Grados:** `A` ($\ge 90$), `B` ($80 - 89.9$), `C` ($65 - 79.9$), `D` ($50 - 64.9$), `F` ($< 50$) y `N/A` (`0` archivos fuente).
- **Quality Gate (`PASSED` / `FAILED`):** Falla (`exit code 1`) si $S_{global} < \text{fail\_under}$ (`65.0`), si un pilar cae bajo su mínimo configurado, o si hay cualquier **Hard Blocker**: `CRITICAL` en `SEC-001`/`SEC-002`, cualquier hallazgo `CRITICAL` (`[quality_gate] fail_on_any_critical = true`, por defecto) o un hallazgo `HIGH`+ de una regla listada en `[quality_gate] blocking_rules` (por defecto `AGENT-001`, `AGENT-002`, `AGENT-003`: código que no compila o no puede ejecutarse no debe aprobar aunque el resto puntúe bien).
- **Supresiones visibles:** el informe muestra cuántos hallazgos se ocultaron por `qeval:ignore` inline o por `[scan].ignore_rules` (`summary.suppressed` en JSON). `qeval scan` los respeta; `qeval check` marca como `TAMPER-004`/`TAMPER-005` las supresiones y cambios de configuración **nuevos**.

### Deuda Técnica Cuantificada (`SQALE` + `Git Churn` desde `v0.3.0`)

Además del score `0-100`, cada evaluación calcula automáticamente el **Principal de Remediación** (minutos, horas y días persona `@ 8h`), el **Technical Debt Ratio (`TDR%`)** frente al coste base de desarrollo (`10 min/SLOC`) con **Rating SQALE (`A`–`E`)**, y prioriza **Hotspots por Interés** combinando la deuda del archivo con su frecuencia de cambio en los últimos 180 días:

$$\text{InterestScore}(file) = \text{Debt}_{\min}(file) \times (1 + \text{commits}_{180d}(file))$$

---

## Comparativa con Herramientas Similares y Benchmark Empírico

`qeval` no pretende sustituir a los linters de estilo ni a plataformas enterprise de servidor, sino unificar en una única CLI *zero-config* cuatro dimensiones que normalmente requieren combinar de 4 a 6 herramientas distintas, añadiendo además detección determinista de **sobre-ingeniería** (`OVER-*`) y **acoplamiento modular** (`ARCH-*`).

### Matriz Comparativa de Capacidades

| Capacidad | `qeval` | `Radon` / `Xenon` | `Bandit` / `Gitleaks` / `Semgrep` | `Ruff` / `Pylint` | `Import-Linter` / `Madge` | `SonarQube` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Multi-lenguaje *zero-config* (Py, JS/TS, Rust/Go...) | Sí | Solo Python | Parcial (`Semgrep` sí; `Bandit` solo Py) | Parcial (`Ruff` solo Py) | Parcial por lenguaje | Sí (requiere servidor/scanner) |
| Complejidad Ciclomática, Cognitiva y MI | Sí | Sí (solo CC/MI) | No | Parcial (reglas McCabe básicas) | No | Sí |
| Grafo de dependencias ($C_a$, $C_e$, $I$) y ciclos Tarjan | Sí | No | No | No | Sí (con config manual) | Limitado |
| Sobre-ingeniería (`ABC` 1 impl, *pass-through*, micro-archivos) | **Sí (`OVER-*` + `--ai`)** | No | No | No | No | Muy limitado |
| Cobertura real + fallback heurístico + tests fantasma | Sí | No | No | No | No | Cobertura (requiere reporte) |
| Secretos + SAST + higiene en un único paso | Sí | No | Sí (requiere combinar herramientas) | Básico (`Ruff` S-rules) | No | Sí |
| Score unificado `0–100` + Quality Gate CLI local | Sí | No | No | No | No | Sí (en servidor) |

### Panorama 2026 de verificadores para agentes

| Herramienta | Enfoque | Qué aporta `qeval` frente a ella |
| :--- | :--- | :--- |
| `desloppify` | Puntuación de "slop" para agentes, con bucle de corrección | Anti-manipulación diferencial (`TAMPER-*`), seguridad SAST/SCA y gate por bloqueantes |
| `aislop` | Lint de patrones de código generado por IA (JS/TS) | Python + JS/TS, imports resueltos contra manifiestos y `.venv`/`node_modules` |
| `sentrux` | Grafo y métricas de arquitectura en tiempo real para agentes | Tests, cobertura fiable, seguridad y detección de manipulación |
| `code-quality` (skills/MCP) | Reglas de estilo como contexto del agente | Verificación determinista posterior al cambio, no solo instrucciones previas |
| `qgate` | Gate de calidad en CI | Delta por huella de hallazgo (renombrados incluidos) y modo *Stop hook* |
| CodeScene MCP / SonarQube Agentic Analysis | Plataformas comerciales con servidor | Local, sin servidor ni cuenta; la configuración de la base impide relajar umbrales |

Ninguna de las anteriores comprueba, en el momento en que el agente termina, si **ha debilitado la propia red de seguridad** (borrar o vaciar tests, añadir `skip`, `noqa`, bajar umbrales, cobertura obsoleta). Ese es el hueco que cubre `qeval check`.

### Falsos positivos de las reglas `AGENT-*` (v0.4.0)

Medido con `qeval scan` sobre repositorios reales sin errores conocidos (`flask`, `requests`, `httpx`, `fastapi`, `pydantic` y varios proyectos JS/TS y Python locales). Hallazgos `HIGH` de `AGENT-*` restantes:

| Hallazgo | Veredicto |
| :--- | :--- |
| `flask`: `from flask import Module` en un ejemplo antiguo | Real (API eliminada) |
| `httpx`: `import sniffio` | Real en sentido estricto: dependencia transitiva no declarada |
| `pydantic`: `Undefined` en un *fixture* de mypy | Real (intencionado en el fixture) |
| `pydantic`: `import micropip` | Falso positivo (solo existe en Pyodide) |

En proyectos JS/TS, el nuevo parser eliminó todos los falsos `OVER-001` (de 45 a 0 en un monorepo con `interface` de solo datos).

### Benchmark Empírico v0.1.0 (`qeval` vs. `radon` y `bandit`)

Resultados medidos directamente en repositorios locales (en el corte v0.1.0) comparando `uv run qeval scan` frente a `uvx radon cc -a -s` y `uvx bandit -r -q` sobre `src/`:

| Proyecto | `qeval` (Global / Pilares) | `radon cc` (Complejidad McCabe) | `bandit` (Seguridad Python) | Diferencia clave observada |
| :--- | :--- | :--- | :--- | :--- |
| **`app_qualityevaluator`** | **`90.8` (Grado A)** · Maint `99.4`, Comp `87.2`, Tests `74.2`, Sec `100.0` | Promedio **`A (4.53)`**; mismos 5 bloques `C` (`12–14`) | `0 High`, `1 Med` (`B314` `ET.parse` sobre `coverage.xml`), `3 Low` (`subprocess` sin shell) | Coincidencia exacta 1:1 en CC; `qeval` añade cobertura/tests y score global |
| **`clasificador_fotos`** | **`76.4` (Grado C)** · Maint `86.3`, Comp `52.6`, Tests `75.0`, Sec `96.4` | `planificar` **`C (12)`**, `exportar` **`C (11)`**, pero `crear_app` **`A (3)`** | **`1 High`** (`B324` `hashlib.sha1` en `miniaturas.py:26`), `4 Low` | Ambos detectan `sha1` y `exportador.py` (`12/11`); `qeval` sí detecta la carga total de `crear_app` (`352` líneas, `CC=78` incluyendo rutas anidadas) y audita el frontend JS (38% SLOC) |
| **`rutas`** | **`46.3` (Grado F)** · Maint `82.0`, Comp `35.9`, Tests `75.0`, Sec `0.0` | `extract` **`F (68)`**, `generate_plans` **`F (53)`**, `_parse_ld_events` **`E (36)`**, `expectations` **`E (33)`**, `index_stops` **`D (27)`** | **`1 Med`** (`B608` SQLi en `postgis.py:292`), `2 Med` (`B314` `ET.fromstring` XML), `3 Low` | Ambos detectan el SQLi en `postgis.py` y los mismos hotspots (`CC=68`, `36`, `33`); `qeval` detecta además URLs con credenciales en `config.py` y `docker-compose.yml` (`SEC-001`), que `bandit` no inspecciona |

---

## Estructura del Repositorio

```text
app_qualityevaluator/
├── SPEC.md                                  # Especificación SDD aprobada
├── pyproject.toml                           # Metadatos PEP 621 y configuración uv
├── uv.lock                                  # Lockfile reproducible gestionado por uv
├── README.md
├── src/qeval/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py                               # Subcomandos scan, init, rules, explain
│   ├── config.py                            # Carga de .qeval.toml y valores por defecto
│   ├── debt.py                              # Estimación SQALE (horas, TDR%, rating A-E) e interés Git Churn
│   ├── models.py                            # Esquema de salida (EvaluationReport, TechnicalDebtSummary, etc.)
│   ├── scanner.py                           # Descubrimiento, .gitignore y supresión inline
│   ├── scoring.py                           # Fórmulas de puntuación, grados A-F, SQALE y Quality Gate
│   ├── ai/
│   │   └── semantic_analyzer.py             # Analizador semántico opcional con google-genai
│   ├── parsers/
│   │   ├── base.py                          # Interfaz LanguageParser y ParsedModule
│   │   ├── python_metrics.py                # Helpers AST: LCOM4, dead code y clones Tipo 2
│   │   ├── python_parser.py                 # AST nativo + tokenize para Python
│   │   ├── jsts_parser.py                   # Parser estructurado JS/TS
│   │   └── generic_parser.py                # Parsers estructurales (Rust, Go, Gherkin .feature) y fallback agnóstico
│   ├── evaluators/
│   │   ├── base.py                          # BaseEvaluator y catálogo RULES_CATALOG (26 reglas)
│   │   ├── modern_idioms.py                 # Regla MAINT-006 (Python 3.11+, SDKs y JS moderno)
│   │   ├── maintainability.py               # MAINT-001 .. MAINT-006
│   │   ├── architecture.py                  # Grafo de dependencias, Tarjan SCC y fronteras ARCH-003
│   │   ├── complexity.py                    # COMP-*, ARCH-*, OVER-*
│   │   ├── coverage_parsers.py              # Parsers XML/LCOV/JSON (global/archivo) y runner (--run-tests)
│   │   ├── tests_pyramid.py                 # Clasificación de Pirámide de Tests y regla TEST-005
│   │   ├── tests_coverage.py                # TEST-001 .. TEST-005 (incluyendo Hotspot Coverage)
│   │   ├── osv_client.py                    # Cliente batch OSV.dev (--live-vulns) con caché local 24h
│   │   ├── security_rules.py                # Secretos, entropía Shannon, SAST JS/TS y SCA local (SEC-005)
│   │   └── security.py                      # SAST AST Python (taint, XXE, Zip Slip) y SEC-001 .. SEC-005
│   └── reporters/
│       ├── terminal.py                      # Salida visual en terminal
│       └── markdown_reporter.py             # Exportadores JSON y Markdown
└── tests/
    ├── test_acceptance_scenarios.py         # Escenarios 1..6 Given/When/Then de SPEC.md
    ├── test_complexity_and_ai.py            # Tarjan SCC, OVER-003, entropía y mock Gemini
    ├── test_evaluators_and_cli.py           # LCOV/JSON, SAST, CLI init/rules/explain
    ├── test_scanner_and_parsers.py          # .gitignore, parsers Python/JS/TS/Go, DRY
    ├── test_scoring_and_models.py           # Fórmulas, grados, serialización y gates
    └── test_v02_sdd_scenarios.py            # Escenarios 7..13 SDD (taint, LCOM4, Rust, hotspots, pirámide, OSV, MAINT-006, SQALE+Churn)
```

---

## Tests y Auto-Evaluación

Ejecuta los 49 tests (incluyendo los 18 escenarios de aceptación end-to-end de [SPEC.md](SPEC.md)) con:

```bash
uv run pytest -v
```

Ejemplo de salida actual (v0.4.0) al auditar el propio repositorio (`uv run qeval scan .`):

```text
╭────────────────────────── qeval · Code Quality Report ──────────────────────────╮
│ Proyecto: app_qualityevaluator (/ruta/a/app_qualityevaluator)
│ Lenguajes: Python (100%) · 38 fuente · 8 tests · 7,721 SLOC
│ Quality Gate: PASSED
│ Hallazgos suprimidos: 2 (inline: 2, config: 0) · SEC-002×2
╰─────────────────────────────────────────────────────────────────────────────────╯

  GLOBAL QUALITY SCORE:  90.9 / 100   [ Grado: A ]   ██████████████████░░

╭─ Desglose por Pilares ──────────────────────────────────────────────────────────╮
│ Pilar                       Peso    Score   Estado   Crit  High  Med   Low      │
│ ─────────────────────────────────────────────────────────────────────────────── │
│ Mantenibilidad               25%     99.2   PASS       0     0     2     0      │
│ Complejidad y Arquitectura   30%     87.1   PASS       0     0     5     2      │
│ Cobertura y Tests            20%     74.8   WARN       0     0     1     0      │
│ Seguridad                    25%    100.0   PASS       0     0     0     0      │
╰─────────────────────────────────────────────────────────────────────────────────╯
```
