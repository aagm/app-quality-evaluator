# Pilares y catálogo de reglas (40 reglas)

[← Volver al README](../README.md)

Lista completa con fórmula y ejemplos: `qeval rules` y `qeval explain <RULE_ID>`.

| Pilar | Peso por defecto | Reglas | Qué evalúa |
| :--- | :---: | :--- | :--- |
| **Mantenibilidad** (`maintainability`) | **25%** | `MAINT-001` .. `MAINT-006`, `AGENT-001` .. `AGENT-005` | Índice de Mantenibilidad, *God Files* (`>400` SLOC) y *Long Functions* (`>50` SLOC), duplicación DRY exacta y estructural Tipo 2, código muerto (`MAINT-005`), tipado/docstrings y **modernización de código/SDKs** (PEP 585/604, `datetime` UTC, Pydantic v2, FastAPI `lifespan`, `google-genai`, JS/TS moderno) |
| **Complejidad y Arquitectura** (`complexity`) | **30%** | `COMP-001`..`003`, `ARCH-001`..`003`, `OVER-001`..`003`, `OVER-AI` | Complejidad Ciclomática (incluyendo funciones anidadas como rutas/closures), Cognitiva, anidamiento, parámetros, cohesión `LCOM4`, grafo de dependencias (Python, JS/TS, Rust y Go: $C_a$, $C_e$, Inestabilidad $I$), ciclos (Tarjan SCC), violación de fronteras de capa (`domain` -> `api` / personalizadas), módulos Hub, abstracciones huérfanas, capas *pass-through*, herencia profunda y micro-archivos |
| **Cobertura y Tests** (`tests`) | **20%** | `TEST-001` .. `TEST-008`, `AGENT-006` | Ingesta de `coverage.xml`, `lcov.info` y `coverage.json`/`coverage-summary.json` (global + por archivo), ejecución `--run-tests` (con soporte `uv.lock`), fallback heurístico estático (tope `75.0`), *test smells* (0 aserciones, tautologías, `time.sleep`, `skipped`, abuso de mocks), *Hotspot Coverage* (`CC > 10` con cobertura baja) y **Pirámide de Testing** (`unit`, `integration`, `e2e`, `uat_bdd` / Gherkin `.feature`) |
| **Seguridad** (`security`) | **25%** | `SEC-001` .. `SEC-005` | Secretos por firma + entropía de Shannon + `.env`/`.pem` fuera de `.gitignore`, SAST con taint tracking intraprocedimental (SQLi/`subprocess shell=True`), XXE (`xml.etree.ElementTree`), Zip/Tar Slip (`extractall`), `eval`/`exec`, `pickle`/`yaml.load`, XSS, cripto/TLS débil, `DEBUG`/`CORS`/`assert` en producción y SCA local + **OSV.dev live** (`--live-vulns`) sobre `requirements.txt`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` y `Cargo.lock` |

## Detalle de reglas

### Mantenibilidad

- **`MAINT-001`**: Índice de Mantenibilidad bajo (`< 65` MEDIUM, `< 40` HIGH).
- **`MAINT-002`**: Archivo monolítico (*God File* `> 400` / `> 800` SLOC) o función extensa (`> 50` / `> 100` SLOC).
- **`MAINT-003`**: Duplicación de código (violación DRY por clones exactos o estructurales Tipo 2 `>= 6` / `>= 10` líneas).
- **`MAINT-004`**: Baja cobertura de anotaciones de tipo (o uso de `: any` en TypeScript) y documentación pública.
- **`MAINT-005`**: Posible código muerto (funciones o métodos privados `_simbolo` sin referencias en el repositorio).
- **`MAINT-006`**: Patrones, APIs y SDKs obsoletos (*Modern Code & SDK Idioms*: `typing.List`/`Optional`, `datetime.utcnow()`, `google.generativeai`, Pydantic v1 `@validator`/`parse_obj`, FastAPI `@app.on_event`, `var` y `JSON.parse(JSON.stringify(...))`).

### Errores típicos de agentes (pilar mantenibilidad)

- **`AGENT-001`** (`CRITICAL`): Error de sintaxis: el archivo no compila (típico de ediciones parciales de un agente).
- **`AGENT-002`** (`HIGH`): Import no resoluble / alucinado. Python: el paquete no está en la stdlib, ni en el proyecto, ni declarado (`pyproject` PEP 621/Poetry/PDM/dependency-groups, `requirements*.txt`, `uv.lock`, `Pipfile`) ni instalado en el `.venv`; o el símbolo importado no existe en el módulo local. JS/TS: rutas relativas inexistentes, alias de `tsconfig` y paquetes que no están en `package.json` ni en `node_modules`. Ignora imports opcionales (`try/except ImportError`, `if TYPE_CHECKING`).
- **`AGENT-003`** (`HIGH`): Nombre no definido en el módulo (erratas como `coupn` en lugar de `coupon`, helpers inventados). Se omiten módulos con ámbito dinámico (`from x import *`, `globals()`, `exec`).
- **`AGENT-004`**: Excepción amplia tragada en silencio (`except: pass` `HIGH`, `except Exception: pass` `MEDIUM`, `catch {}` / `.catch(() => {})` en JS/TS).
- **`AGENT-005`**: Stub o implementación pendiente (`raise NotImplementedError` / `...` fuera de clases abstractas y `Protocol`, `throw new Error('not implemented')`, `TODO: implement`).

### Complejidad, arquitectura y sobre-ingeniería

- **`COMP-001`**: Complejidad ciclomática McCabe elevada (`> 10` MEDIUM, `> 20` HIGH, `> 35` CRITICAL), desglosando también closures/endpoints anidados (`crear_app.endpoint`).
- **`COMP-002`**: Complejidad cognitiva (`> 15`), anidamiento profundo (`> 3`) o exceso de parámetros (`> 5`).
- **`COMP-003`**: Baja cohesión de clase (`LCOM4 > 1` en clases con `>= 6` métodos y `>= 4` atributos en componentes inconexas).
- **`ARCH-001`**: Acoplamiento modular excesivo (módulos Hub / *God Module* y violaciones del Principio de Dependencias Estables SDP).
- **`ARCH-002`**: Dependencias circulares entre módulos detectadas mediante componentes fuertemente conexas de Tarjan (Python, JS/TS, Rust y Go).
- **`ARCH-003`**: Violaciones de fronteras entre capas arquitectónicas (`domain`/`models` -> `api`/`routes`/`cli`/`ui` por defecto y reglas `[[architecture.forbidden_imports]]`).
- **`OVER-001`**: Abstracciones huérfanas / especulativas (`ABC`, `Protocol`, `interface`, `trait` de Rust o `interface` de Go con 0 o 1 única implementación en aplicaciones).
- **`OVER-002`**: Capas *Pass-Through* (*Middle-Man* con $\ge 80\%$ de delegación trivial) o árboles de herencia profunda (`> 3`).
- **`OVER-003`**: Fragmentación excesiva en micro-archivos boilerplate o sobrecarga de dependencias por KLOC.
- **`OVER-AI`**: Auditoría semántica opcional con Gemini (`gemini-4-hydrogen` por defecto) o Claude (`claude-opus-5-5` por defecto) sobre sobre-ingeniería y desviaciones arquitectónicas.

### Cobertura y tests

- **`AGENT-006`** (`HIGH`, pilar tests): Test que parchea (`mock.patch`, `monkeypatch.setattr`, `patch.object`) el mismo objeto que después invoca: el test se prueba a sí mismo.
- **`TEST-006`** (`MEDIUM`): Reporte de cobertura no fiable (sin datos por archivo, sin ningún archivo del proyecto o más antiguo que el código). Se descarta y el pilar vuelve al modo estático.
- **`TEST-007`** (`HIGH`, solo `qeval check`): Cobertura de las **líneas cambiadas** por debajo de `min_diff_coverage` (80% por defecto), con la lista de líneas sin cubrir por archivo. Un reporte anterior a los cambios se marca `MEDIUM` (`HIGH` con `require_diff_coverage = true`).
- **`TEST-008`** (`HIGH`, solo `qeval check --run-tests`): La suite de tests falla; el mensaje incluye los tests `FAILED`.
- **`TEST-001`**: Cobertura de líneas (y ramas si está disponible) por debajo del umbral (`< 80%` / `< 50%`).
- **`TEST-002`**: Fallback heurístico estático cuando no existe reporte de cobertura (`test_sloc / source_sloc` y mapeo módulo-a-test, score máximo `75.0`).
- **`TEST-003`**: *Test smells*: tests fantasma con 0 aserciones, aserciones tautológicas (`assert True` / `expect(true).toBe(true)`), bloqueos `time.sleep()`, ratio excesivo de `skip` (`> 10%`) o abuso de mocks (`> 5`).
- **`TEST-004`**: *Hotspot Coverage*: módulos con funciones complejas (`CC > max_cyclomatic`) y cobertura por archivo insuficiente (`< 60%` MEDIUM, `< 40%` HIGH).
- **`TEST-005`**: *Pirámide de Testing*: clasifica automáticamente los tests en `unit`, `integration`, `e2e` (Playwright/Cypress/Selenium) y `uat_bdd` (`.feature` Gherkin / BDD), detectando pirámides invertidas (`< 30%` unitarios), E2E/integración sobre-mockeados y aplicaciones sin pruebas integradas.

### Seguridad

- **`SEC-001`**: Secretos literales (AWS, GCP/Gemini, GitHub, Stripe, JWT, Private Keys), entropía Shannon (`> 3.8`) o `.env`/`.pem` no ignorados. Una URL con credenciales hacia un servidor local o interno (`localhost`, `127.*`, `host.docker.internal` o un servicio de Docker sin dominio, como `database`) en un `.env.test*`, `.env.testing*`, `.env.ci*` o `.env.e2e*` es `LOW`: es la base de datos de los tests. Un texto con espacios que acaba en puntuación (`'Enter your old password.'`) es un mensaje y no cuenta como secreto; una frase de contraseña sin puntuación final, sí.
- **`SEC-002`**: SAST con taint tracking intraprocedimental (SQLi en variables intermedias, `subprocess shell=True`), XXE (`xml.etree.ElementTree.fromstring`/`parse`), Zip/Tar Slip (`extractall` sin `filter=`), `eval`/`exec`, `os.system`, deserialización `pickle`/`yaml.load` sin `SafeLoader`, y XSS (`innerHTML` / `dangerouslySetInnerHTML`).
- **`SEC-003`**: Criptografía débil (`md5`/`sha1`), aleatoriedad no criptográfica (`random`/`Math.random`) en tokens o TLS deshabilitado (`verify=False`).
- **`SEC-004`**: `DEBUG = True`, CORS permisivo (`*`), `assert` en código de producción o dependencias sin versión fijada en manifiestos.
- **`SEC-005`**: Análisis SCA multi-ecosistema (`PyPI`, `npm`, `crates.io`) sobre `requirements.txt`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` y `Cargo.lock` con soporte offline integrado o consulta en tiempo real a OSV.dev (`--live-vulns`, caché local 24h).

### Manipulación del control de calidad (solo `qeval check`)

- **`TAMPER-006`** (solo `qeval check`): el cambio marca como generado (`@generated`, `DO NOT EDIT`...) un archivo que se analizaba en la base (`HIGH`), o añade un archivo nuevo ya marcado (`MEDIUM`). El código generado no se analiza, así que la cabecera no puede usarse para esconder código.
- **`TAMPER-001` .. `TAMPER-005`** (solo `qeval check`): archivos de test borrados, tests debilitados (menos aserciones, tautologías, tests eliminados), `skip`/`xfail` nuevos, supresiones nuevas (`noqa`, `type: ignore`, `eslint-disable`, `qeval:ignore`, `pragma: no cover`...) y cambios en la configuración de calidad (`.qeval.toml`, `.qevalignore`, `[tool.*]` de `pyproject`, configuración de `pytest`/`coverage`/`ruff`/`mypy`/`eslint`/`jest`...).
