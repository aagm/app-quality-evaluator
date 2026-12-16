# `qeval` (`app-quality-evaluator`)

CLI que mide la calidad técnica de un proyecto (Python, JS/TS, Rust y Go) en cuatro pilares y la resume en una nota de `0` a `100` con *Quality Gate*:

| Pilar | Peso | Qué mira |
| :--- | :---: | :--- |
| **Mantenibilidad** | 25% | Índice de mantenibilidad, archivos y funciones largos, duplicación, código muerto, tipado y APIs obsoletas |
| **Complejidad y arquitectura** | 30% | Complejidad ciclomática y cognitiva, cohesión, acoplamiento, ciclos, fronteras de capa y sobre-ingeniería |
| **Cobertura y tests** | 20% | Cobertura real (o heurística sin reporte), *test smells*, *hotspots* sin cubrir y pirámide de tests |
| **Seguridad** | 25% | Secretos, SAST con *taint tracking*, cripto débil, configuración insegura y dependencias vulnerables (OSV.dev) |

Todo el análisis es local y determinista; el análisis semántico con IA (`--ai`, con Gemini o con Claude) es opcional. Está desarrollada con *Spec-Driven Development*: el contrato completo está en [SPEC.md](SPEC.md).

**Pensada también para agentes de código (`v0.4.0`).** Detecta los errores típicos del código generado por IA (imports alucinados, nombres no definidos, stubs, excepciones tragadas, tests que mockean lo que prueban). Con `qeval check` compara el árbol de trabajo con una base git: falla por lo que empeora, por las líneas nuevas sin tests y por la **manipulación del propio control de calidad** (tests borrados o debilitados, `skip`, supresiones, umbrales relajados). Como *Stop hook* de Claude Code, impide que el agente dé la tarea por terminada si empeora la calidad.

## Instalación

Requiere Python `>= 3.11` y [`uv`](https://docs.astral.sh/uv/):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # si aún no tienes uv
export PATH="$HOME/.local/bin:$PATH"

uv sync                          # paquete en modo editable + dependencias dev (pytest, pytest-cov)
uv run qeval --version
uv tool install --editable .     # opcional: `qeval` disponible en cualquier carpeta

# Sin instalación global, desde otra carpeta:
uv run --project /ruta/a/app_qualityevaluator qeval scan /ruta/al/proyecto

# Extras opcionales: `ai` (Gemini, google-genai), `claude` (Claude, anthropic) y `ui` (typer, rich, pydantic)
uv sync --extra ai       # --ai con Gemini: requiere GEMINI_API_KEY
uv sync --extra claude   # --ai con Claude: `ant auth login` o ANTHROPIC_API_KEY
uv sync --extra ui
```

## Inicio rápido

```bash
qeval scan .                         # informe completo en terminal
qeval scan . -f json -o report.json  # o markdown
qeval check .                        # ¿qué ha empeorado respecto al último commit?
qeval check . --run-tests            # además: tests en verde y líneas cambiadas cubiertas
qeval init .                         # genera un .qeval.toml inicial
qeval explain AGENT-002              # fórmula y ejemplos de una regla
qeval scan . --ai --ai-provider claude   # revisión semántica opcional con Claude (o Gemini, por defecto)
```

Para que un agente de Claude Code no pueda terminar con regresiones, añade a `.claude/settings.json` (o `settings.local.json`) del proyecto:

```json
{
  "hooks": {
    "Stop": [
      { "hooks": [ { "type": "command", "command": "qeval check --hook", "timeout": 300 } ] }
    ]
  }
}
```

## Documentación

| Documento | Contenido |
| :--- | :--- |
| [docs/reglas.md](docs/reglas.md) | Las 40 reglas por pilar, con umbrales y severidades |
| [docs/cli.md](docs/cli.md) | `qeval scan` y sus flags, `init`, `rules`, `explain` y códigos de salida |
| [docs/qeval-check.md](docs/qeval-check.md) | Verificación diferencial, detección de manipulación, cobertura del cambio e integración con Claude Code |
| [docs/configuracion.md](docs/configuracion.md) | `.qeval.toml` completo y supresión inline (`qeval:ignore`) |
| [docs/puntuacion.md](docs/puntuacion.md) | Fórmulas por pilar, nota global, grados, Quality Gate y deuda técnica (SQALE + git churn) |
| [docs/comparativa.md](docs/comparativa.md) | Comparativa con otras herramientas, falsos positivos medidos y benchmarks |
| [docs/desarrollo.md](docs/desarrollo.md) | Estructura del repositorio, tests y auto-evaluación |
| [SPEC.md](SPEC.md) | Especificación completa y escenarios de aceptación |

## Tests

```bash
uv run pytest -v     # 56 tests, incluidos los 19 escenarios de aceptación de SPEC.md
uv run qeval scan .  # auto-evaluación: 90.9 / 100, grado A
```
