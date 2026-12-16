# Comparativa con otras herramientas y benchmarks

[← Volver al README](../README.md)

`qeval` no pretende sustituir a los linters de estilo ni a plataformas enterprise de servidor, sino unificar en una única CLI *zero-config* cuatro dimensiones que normalmente requieren combinar de 4 a 6 herramientas distintas, añadiendo además detección determinista de **sobre-ingeniería** (`OVER-*`) y **acoplamiento modular** (`ARCH-*`).

## Matriz Comparativa de Capacidades

| Capacidad | `qeval` | `Radon` / `Xenon` | `Bandit` / `Gitleaks` / `Semgrep` | `Ruff` / `Pylint` | `Import-Linter` / `Madge` | `SonarQube` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Multi-lenguaje *zero-config* (Py, JS/TS, Rust/Go...) | Sí | Solo Python | Parcial (`Semgrep` sí; `Bandit` solo Py) | Parcial (`Ruff` solo Py) | Parcial por lenguaje | Sí (requiere servidor/scanner) |
| Complejidad Ciclomática, Cognitiva y MI | Sí | Sí (solo CC/MI) | No | Parcial (reglas McCabe básicas) | No | Sí |
| Grafo de dependencias ($C_a$, $C_e$, $I$) y ciclos Tarjan | Sí | No | No | No | Sí (con config manual) | Limitado |
| Sobre-ingeniería (`ABC` 1 impl, *pass-through*, micro-archivos) | **Sí (`OVER-*` + `--ai`)** | No | No | No | No | Muy limitado |
| Cobertura real + fallback heurístico + tests fantasma | Sí | No | No | No | No | Cobertura (requiere reporte) |
| Secretos + SAST + higiene en un único paso | Sí | No | Sí (requiere combinar herramientas) | Básico (`Ruff` S-rules) | No | Sí |
| Score unificado `0–100` + Quality Gate CLI local | Sí | No | No | No | No | Sí (en servidor) |

## Panorama 2026 de verificadores para agentes

| Herramienta | Enfoque | Qué aporta `qeval` frente a ella |
| :--- | :--- | :--- |
| `desloppify` | Puntuación de "slop" para agentes, con bucle de corrección | Anti-manipulación diferencial (`TAMPER-*`), seguridad SAST/SCA y gate por bloqueantes |
| `aislop` | Lint de patrones de código generado por IA (JS/TS) | Python + JS/TS, imports resueltos contra manifiestos y `.venv`/`node_modules` |
| `sentrux` | Grafo y métricas de arquitectura en tiempo real para agentes | Tests, cobertura fiable, seguridad y detección de manipulación |
| `code-quality` (skills/MCP) | Reglas de estilo como contexto del agente | Verificación determinista posterior al cambio, no solo instrucciones previas |
| `qgate` | Gate de calidad en CI | Delta por huella de hallazgo (renombrados incluidos) y modo *Stop hook* |
| CodeScene MCP / SonarQube Agentic Analysis | Plataformas comerciales con servidor | Local, sin servidor ni cuenta; la configuración de la base impide relajar umbrales |

Ninguna de las anteriores comprueba, en el momento en que el agente termina, si **ha debilitado la propia red de seguridad** (borrar o vaciar tests, añadir `skip`, `noqa`, bajar umbrales, cobertura obsoleta). Ese es el hueco que cubre `qeval check`.

## Falsos positivos de las reglas `AGENT-*` (v0.4.0)

Medido con `qeval scan` sobre repositorios reales sin errores conocidos (`flask`, `requests`, `httpx`, `fastapi`, `pydantic` y varios proyectos JS/TS y Python locales). Hallazgos `HIGH` de `AGENT-*` restantes:

| Hallazgo | Veredicto |
| :--- | :--- |
| `flask`: `from flask import Module` en un ejemplo antiguo | Real (API eliminada) |
| `httpx`: `import sniffio` | Real en sentido estricto: dependencia transitiva no declarada |
| `pydantic`: `Undefined` en un *fixture* de mypy | Real (intencionado en el fixture) |
| `pydantic`: `import micropip` | Falso positivo (solo existe en Pyodide) |

En proyectos JS/TS, el nuevo parser eliminó todos los falsos `OVER-001` (de 45 a 0 en un monorepo con `interface` de solo datos).

## Benchmark Empírico v0.1.0 (`qeval` vs. `radon` y `bandit`)

Resultados medidos directamente en repositorios locales (en el corte v0.1.0) comparando `uv run qeval scan` frente a `uvx radon cc -a -s` y `uvx bandit -r -q` sobre `src/`:

| Proyecto | `qeval` (Global / Pilares) | `radon cc` (Complejidad McCabe) | `bandit` (Seguridad Python) | Diferencia clave observada |
| :--- | :--- | :--- | :--- | :--- |
| **`app_qualityevaluator`** | **`90.8` (Grado A)** · Maint `99.4`, Comp `87.2`, Tests `74.2`, Sec `100.0` | Promedio **`A (4.53)`**; mismos 5 bloques `C` (`12–14`) | `0 High`, `1 Med` (`B314` `ET.parse` sobre `coverage.xml`), `3 Low` (`subprocess` sin shell) | Coincidencia exacta 1:1 en CC; `qeval` añade cobertura/tests y score global |
| **`clasificador_fotos`** | **`76.4` (Grado C)** · Maint `86.3`, Comp `52.6`, Tests `75.0`, Sec `96.4` | `planificar` **`C (12)`**, `exportar` **`C (11)`**, pero `crear_app` **`A (3)`** | **`1 High`** (`B324` `hashlib.sha1` en `miniaturas.py:26`), `4 Low` | Ambos detectan `sha1` y `exportador.py` (`12/11`); `qeval` sí detecta la carga total de `crear_app` (`352` líneas, `CC=78` incluyendo rutas anidadas) y audita el frontend JS (38% SLOC) |
| **`rutas`** | **`46.3` (Grado F)** · Maint `82.0`, Comp `35.9`, Tests `75.0`, Sec `0.0` | `extract` **`F (68)`**, `generate_plans` **`F (53)`**, `_parse_ld_events` **`E (36)`**, `expectations` **`E (33)`**, `index_stops` **`D (27)`** | **`1 Med`** (`B608` SQLi en `postgis.py:292`), `2 Med` (`B314` `ET.fromstring` XML), `3 Low` | Ambos detectan el SQLi en `postgis.py` y los mismos hotspots (`CC=68`, `36`, `33`); `qeval` detecta además URLs con credenciales en `config.py` y `docker-compose.yml` (`SEC-001`), que `bandit` no inspecciona |
