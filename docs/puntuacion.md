# Modelo de puntuación, Quality Gate y deuda técnica

[← Volver al README](../README.md)

## Fórmula General por Pilar (`[0, 100]`)

Cada pilar (excepto Seguridad) combina **métricas continuas (60%)** con **penalización por densidad de hallazgos (40%)**:

$$S_p = \text{clamp}\Big(0.6 \cdot S_{metrics} + 0.4 \cdot (100 - P_{findings}),\; 0,\; 100\Big)$$

1. **Score de Métricas Continuas ($S_{metrics}$):** Cada métrica cuantitativa se normaliza linealmente entre su umbral óptimo ($T_{opt} \to 100$) y su umbral crítico ($T_{crit} \to 0$):

$$S_m = 100 \cdot \text{clamp}\left(\frac{T_{crit} - v}{T_{crit} - T_{opt}},\; 0,\; 1\right)$$

2. **Penalización por Densidad de Hallazgos ($P_{findings}$):** Para evaluar de forma justa tanto repositorios pequeños como grandes, los hallazgos `HIGH`, `MEDIUM` y `LOW` se ponderan por miles de líneas lógicas ($KLOC = \max(0.5,\; \text{SLOC} / 1000)$), mientras que los `CRITICAL` **nunca se diluyen**:

$$P_{findings} = \min\left(100,\; w_{crit} \cdot N_{CRITICAL} + \frac{10 \cdot N_{HIGH} + 4 \cdot N_{MEDIUM} + 1 \cdot N_{LOW}}{KLOC^{0.7}}\right)$$

   donde $w_{crit} = 25$ por defecto y $w_{crit} = 30$ en Seguridad.

## Qué Evalúa Cada Pilar

| Pilar | Peso | Qué mide en $S_{metrics}$ | Qué penaliza en $P_{findings}$ | Regla especial |
| :--- | :---: | :--- | :--- | :--- |
| **Mantenibilidad** | 25% | MI promedio ponderado (`80`..`30`), Duplicación DRY (`2%`..`20%`), Tipado (`85%`..`20%`), Docstrings (`70%`..`10%`) | Archivos MI `<65`/`<40`, *God Files* (`>400`/`>800` SLOC), *Long Functions* (`>50`/`>100` SLOC), clones exactos/Tipo 2 $\ge 10$ líneas, *dead code* (`MAINT-005`) e idioms/SDKs obsoletos (`MAINT-006`) | — |
| **Complejidad y Arquitectura** | 30% | CC promedio (`2.5`..`15`), CC máxima (`8`..`30`), % módulos en ciclos (`0%`..`30%`) | `COMP-001/002/003` (`LCOM4`), módulos Hub y violaciones SDP (`ARCH-001`), ciclos Tarjan (`ARCH-002`), fronteras de capa (`ARCH-003`), `OVER-001/002/003` y `OVER-AI` | `OVER-001` solo aplica si `project.type == "application"` |
| **Cobertura y Tests** | 20% | **Con reporte:** cobertura de líneas (`85%`..`20%`). **Sin reporte:** ratio test/código (`0.6`..`0`) y mapeo módulo-test (`80%`..`0%`) | Cobertura `<80%`/`<50%`, ausencia de tests, ratio `<0.5`, *Hotspot Coverage* (`TEST-004`), desequilibrio de pirámide (`TEST-005`), tests fantasma, tautologías, `time.sleep`, `skip` (`>10%`) y mocks (`>5`) | Sin reporte real (`coverage.xml` / `lcov.info` / `coverage.json`), la puntuación queda **acotada a `75.0 / 100`** |
| **Seguridad** | 25% | No usa métricas promediadas que oculten brechas | Secretos / entropía / `.env` expuesto (`SEC-001`), SAST con taint tracking + XXE + Zip Slip (`SEC-002`), cripto/TLS (`SEC-003`), higiene/assert (`SEC-004`) y SCA local + OSV.dev `--live-vulns` (`SEC-005`) | $S_{sec} = \max(0,\; 100 - P_{findings})$ con $-30$ mínimo por `CRITICAL` |

## Global Quality Score, Grados y Quality Gate

$$S_{global} = 0.25 \cdot S_{maint} + 0.30 \cdot S_{comp} + 0.20 \cdot S_{tests} + 0.25 \cdot S_{sec}$$

- **Grados:** `A` ($\ge 90$), `B` ($80 - 89.9$), `C` ($65 - 79.9$), `D` ($50 - 64.9$), `F` ($< 50$) y `N/A` (`0` archivos fuente).
- **Quality Gate (`PASSED` / `FAILED`):** Falla (`exit code 1`) si $S_{global} < \text{fail\_under}$ (`65.0`), si un pilar cae bajo su mínimo configurado, o si hay cualquier **Hard Blocker**: `CRITICAL` en `SEC-001`/`SEC-002`, cualquier hallazgo `CRITICAL` (`[quality_gate] fail_on_any_critical = true`, por defecto) o un hallazgo `HIGH`+ de una regla listada en `[quality_gate] blocking_rules` (por defecto `AGENT-001`, `AGENT-002`, `AGENT-003`: código que no compila o no puede ejecutarse no debe aprobar aunque el resto puntúe bien).
- **Supresiones visibles:** el informe muestra cuántos hallazgos se ocultaron por `qeval:ignore` inline o por `[scan].ignore_rules` (`summary.suppressed` en JSON). `qeval scan` los respeta; `qeval check` marca como `TAMPER-004`/`TAMPER-005` las supresiones y cambios de configuración **nuevos**.

## Deuda Técnica Cuantificada (`SQALE` + `Git Churn` desde `v0.3.0`)

Además del score `0-100`, cada evaluación calcula automáticamente el **Principal de Remediación** (minutos, horas y días persona `@ 8h`), el **Technical Debt Ratio (`TDR%`)** frente al coste base de desarrollo (`10 min/SLOC`) con **Rating SQALE (`A`–`E`)**, y prioriza **Hotspots por Interés** combinando la deuda del archivo con su frecuencia de cambio en los últimos 180 días:

$$\text{InterestScore}(file) = \text{Debt}_{\min}(file) \times (1 + \text{commits}_{180d}(file))$$
