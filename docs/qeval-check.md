# `qeval check`: verificación diferencial para agentes

[← Volver al README](../README.md)

Analiza la base git (`--base`, por defecto `HEAD`; para ramas se usa el `merge-base`) y el árbol de trabajo **con la misma configuración**, y solo falla por lo que ha cambiado: hallazgos nuevos, hallazgos empeorados y señales de manipulación (`TAMPER-*`). La base se exporta con `git archive` a un directorio temporal: no toca el índice, el `stash` ni el árbol de trabajo. Como el código generado no se analiza, poner una cabecera `@generated` o `DO NOT EDIT` a un archivo escrito a mano es `TAMPER-006`.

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

**Cobertura de las líneas cambiadas (`v0.4.0`).** `qeval check` cruza las líneas añadidas o modificadas (`git diff -U0` contra la base, más los archivos nuevos sin seguimiento) con un reporte de cobertura **por línea**: `coverage.xml` (Cobertura), `lcov.info`, `coverage.json` (coverage.py) o `coverage/coverage-final.json` (Istanbul/Jest/Vitest). Solo cuentan las líneas de código de archivos fuente (no tests, comentarios ni líneas en blanco). Un archivo cambiado que no aparece en el reporte, porque ningún test lo importa, cuenta como no cubierto. Con `--run-tests` ejecuta antes la suite (`pytest --cov --cov-report=xml` o `npm test -- --coverage`), así el reporte siempre es reciente; si la suite falla, el check falla con `TEST-008`. Si no termina en `[tests] timeout_seconds` (600 s por defecto), se detiene y cuenta como tests no ejecutados; en un monorepo, define `[tests] command` con solo los tests unitarios (ver [configuración](configuracion.md)). Sin `--run-tests` usa el reporte existente solo si es posterior a los cambios.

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

## Integración con Claude Code (*Stop hook*)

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
