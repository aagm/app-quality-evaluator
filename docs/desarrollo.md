# Desarrollo: estructura del repositorio y tests

[← Volver al README](../README.md)

## Estructura del repositorio

```text
app_qualityevaluator/
├── README.md                                # Portada: qué es, instalación e inicio rápido
├── SPEC.md                                  # Especificación SDD (contrato, fórmulas y escenarios Given/When/Then)
├── docs/                                    # Documentación de referencia (reglas, CLI, check, config, puntuación...)
├── pyproject.toml                           # Metadatos PEP 621 y configuración uv
├── uv.lock                                  # Lockfile reproducible gestionado por uv
├── src/qeval/
│   ├── cli.py                               # Subcomandos scan, check, init, rules, explain
│   ├── pipeline.py                          # Orquestación de un escaneo (ScanOptions, run_scan_pipeline)
│   ├── check.py                             # qeval check: base vs. árbol de trabajo, render y modo hook
│   ├── delta.py                             # Git (archive, diff), delta de hallazgos y detectores TAMPER-*
│   ├── diffcov.py                           # Cobertura de líneas cambiadas (TEST-007, TEST-008)
│   ├── config.py                            # Carga de .qeval.toml y valores por defecto
│   ├── debt.py                              # Estimación SQALE (horas, TDR%, rating A-E) e interés Git Churn
│   ├── models.py                            # Esquema de salida (EvaluationReport, Finding, ReportSummary...)
│   ├── scanner.py                           # Descubrimiento, .gitignore/.qevalignore y supresión inline
│   ├── scoring.py                           # Fórmulas de puntuación, grados A-F, bloqueantes y Quality Gate
│   ├── ai/
│   │   ├── semantic_analyzer.py             # Analizador semántico opcional (resumen, prompt y elección de proveedor)
│   │   └── claude_backend.py                # Backend de Claude (SDK anthropic, salida JSON con esquema)
│   ├── parsers/
│   │   ├── base.py                          # Interfaz LanguageParser, ParsedModule y ProjectContext
│   │   ├── python_metrics.py                # Helpers AST: LCOM4, dead code y clones Tipo 2
│   │   ├── python_parser.py                 # AST nativo + tokenize para Python
│   │   ├── jsts_parser.py                   # Parser JS/TS con lexer (comentarios/strings) y bloques balanceados
│   │   └── generic_parser.py                # Rust, Go, Gherkin .feature y fallback agnóstico
│   ├── evaluators/
│   │   ├── base.py                          # BaseEvaluator y catálogo RULES_CATALOG (40 reglas)
│   │   ├── agent_common.py                  # Utilidades compartidas de las reglas AGENT-*
│   │   ├── agent_rules.py                   # AGENT-001, 003, 004, 005 y 006
│   │   ├── agent_py_imports.py              # AGENT-002 Python (stdlib, proyecto, manifiestos, .venv)
│   │   ├── agent_js_imports.py              # AGENT-002 JS/TS (rutas, tsconfig, package.json, node_modules)
│   │   ├── modern_idioms.py                 # MAINT-006 (Python 3.11+, SDKs y JS moderno)
│   │   ├── maintainability.py               # MAINT-001 .. MAINT-006
│   │   ├── architecture.py                  # Grafo de dependencias, Tarjan SCC y fronteras ARCH-003
│   │   ├── complexity.py                    # COMP-*, ARCH-*, OVER-*
│   │   ├── coverage_parsers.py              # Reportes XML/LCOV/JSON/Istanbul (global, archivo y línea) y runner
│   │   ├── tests_pyramid.py                 # Pirámide de tests y TEST-005
│   │   ├── tests_coverage.py                # TEST-001 .. TEST-006 (incluye Hotspot Coverage y cobertura no fiable)
│   │   ├── osv_client.py                    # Cliente batch OSV.dev (--live-vulns) con caché local 24h
│   │   ├── security_rules.py                # Secretos, entropía Shannon, SAST JS/TS y SCA local (SEC-005)
│   │   └── security.py                      # SAST AST Python (taint, XXE, Zip Slip) y SEC-001 .. SEC-005
│   └── reporters/
│       ├── terminal.py                      # Salida visual en terminal
│       └── markdown_reporter.py             # Exportadores JSON y Markdown
└── tests/
    ├── test_acceptance_scenarios.py         # Escenarios 1..6 de SPEC.md
    ├── test_ai_providers.py                 # --ai con Gemini o Claude (proveedor, petición, rechazos)
    ├── test_complexity_and_ai.py            # Tarjan SCC, OVER-003, entropía y mock Gemini
    ├── test_evaluators_and_cli.py           # LCOV/JSON, SAST, CLI init/rules/explain
    ├── test_scanner_and_parsers.py          # .gitignore, parsers Python/JS/TS/Go, DRY
    ├── test_scoring_and_models.py           # Fórmulas, grados, serialización y gates
    ├── test_v02_sdd_scenarios.py            # Escenarios 7..13 (taint, LCOM4, Rust, hotspots, pirámide, OSV, SQALE)
    └── test_v04_agent_scenarios.py          # Escenarios 14..19 (AGENT-*, TAMPER-*, qeval check, hook, cobertura del cambio, JS/TS)
```

## Tests y auto-evaluación

Ejecuta los 56 tests (incluyendo los 19 escenarios de aceptación end-to-end de [SPEC.md](../SPEC.md)) con:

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
