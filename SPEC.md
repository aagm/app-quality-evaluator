# Especificación Técnica: `qeval` (`app-quality-evaluator`)

> **Metadato de Especificación (SDD)**
> - **Herramienta CLI:** `qeval` (paquete Python: `app-quality-evaluator`)
> - **Versión de Spec:** `0.2.0`
> - **Fecha:** 2026-11-20
> - **Estado:** `APPROVED — Validada para implementación`
> - **Stack Objetivo:** Python >= 3.11, `Typer`, `Rich`, `Pydantic` v2, `google-genai` (opcional para análisis semántico)

---

## 1. Resumen Ejecutivo y Principios de Diseño

`qeval` es una herramienta de línea de comandos diseñada para evaluar de forma integral la calidad técnica del código fuente de una aplicación. A diferencia de los linters tradicionales centrados únicamente en estilo o errores sintácticos, `qeval` combina análisis estático determinista con métricas arquitectónicas y evaluación semántica opcional asistida por IA para auditar cuatro pilares fundamentales:

1. **Mantenibilidad** (`maintainability`)
2. **Complejidad, Sobre-ingeniería y Acoplamiento Arquitectónico** (`complexity`)
3. **Cobertura y Calidad de Tests** (`tests`)
4. **Seguridad** (`security`)

### Principios de Diseño

1. **Determinismo Base:** El cálculo de métricas, la detección de grafos de dependencias, la cobertura y las reglas SAST/secretos funcionan 100% en local y de forma determinista sin requerir conexión a Internet ni claves API.
2. **Cero Configuración Obligatoria (*Zero-Config*):** Ejecutar `qeval scan .` en la raíz de cualquier repositorio debe funcionar inmediatamente mediante autodetección de lenguajes, respeto a `.gitignore` e ingesta automática de reportes de cobertura existentes.
3. **Soporte Multi-Lenguaje con Profundidad Progresiva:**
   - **Nivel 1 (AST Nativo):** Python (`ast` estándar de Python) con resolución exacta de símbolos, imports, herencia, complejidad y docstrings.
   - **Nivel 2 (Parser Estructurado JS/TS):** JavaScript y TypeScript (`.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`) mediante tokenizador/analizador léxico estructurado (o `tree-sitter` si está disponible) para funciones, clases, imports ESM/CommonJS, tipos `any` y JSDoc.
   - **Nivel 3 (Agnóstico / Heurísticas Universales):** Fallback basado en indentación, conteo de estructuras de control, bloques duplicados, entropía de secretos y patrones SAST comunes para Go, Java, Rust, Ruby, etc.
4. **Accionabilidad sobre Ruido:** Cada penalización en la puntuación debe estar vinculada a hallazgos concretos (`Finding`) con archivo, rango de líneas, severidad, métrica medida frente al umbral y recomendación de remediación.
5. **Enfoque Híbrido Estático + IA (`--ai`):** La IA nunca sustituye a las métricas matemáticas; recibe un resumen estructurado (topología del grafo de dependencias, abstracciones sospechosas y funciones hotspot) para diagnosticar **sobre-ingeniería semántica** y **desviaciones arquitectónicas** que las reglas sintácticas no pueden inferir.
6. **Preparado para CI/CD (*Quality Gates*):** Códigos de salida semánticos, exportación estructurada en JSON/Markdown y bloqueo configurable por umbrales globales, por pilar o por severidad crítica.

---

## 2. Arquitectura del Sistema

El flujo de ejecución de `qeval` sigue una arquitectura de *pipeline* modular en seis etapas desacopladas.

```mermaid
flowchart TD
    CLI["CLI Entrypoint (Typer: qeval scan / init / rules / explain)"] --> Config["Config Loader (.qeval.toml + CLI Flags)"]
    Config --> Scanner["Discovery and File Scanner (.gitignore, source/test/config, language)"]
    Scanner --> Parsers["Language Adapters / Parsers (Python AST, JS/TS Lexer, Generic)"]

    Parsers --> Eval1["MaintainabilityEvaluator"]
    Parsers --> Eval2["ComplexityArchitectureEvaluator"]
    Parsers --> Eval3["TestCoverageEvaluator"]
    Parsers --> Eval4["SecurityEvaluator"]

    Eval2 --> Graph["Dependency Graph and Tarjan SCC"]
    Graph --> Eval2

    Eval1 --> Aggregator["Findings and Metrics Aggregator"]
    Eval2 --> Aggregator
    Eval3 --> Aggregator
    Eval4 --> Aggregator

    Aggregator -. "Opcional (--ai)" .-> AI["AI Semantic Analyzer (Gemini via google-genai o Claude via anthropic)"]
    AI -.-> Aggregator

    Aggregator --> Engine["Scoring and Quality Gate Engine"]
    Engine --> Rep1["TerminalReporter (Rich)"]
    Engine --> Rep2["JsonReporter"]
    Engine --> Rep3["MarkdownReporter"]
```

### Componentes Principales

1. **Discovery & File Scanner (`scanner`)**
   - Recorre el directorio objetivo respetando `.gitignore`, `.qevalignore` y exclusiones estándar (`.git`, `node_modules`, `.venv`, `venv`, `dist`, `build`, `__pycache__`, `.pytest_cache`).
   - Clasifica cada archivo en una de tres categorías: `source`, `test`, o `config` (manifiestos como `pyproject.toml`, `package.json`, `requirements.txt`, `.env*`, Dockerfiles).
   - Detecta el lenguaje principal y secundarios del proyecto.

2. **Language Adapters / Parsers (`parsers`)**
   - Transforman cada archivo en una representación intermedia unificada (`ParsedModule`) que expone: `loc`, `sloc` (líneas lógicas sin comentarios ni blancos), `comment_lines`, lista de `ParsedFunction`, `ParsedClass`, `ImportEdge`, `InterfaceOrAbstract`, y tokens normalizados para detección de duplicados.
   - Implementan una interfaz común `LanguageParser`.

3. **Core Evaluators (`evaluators`)**
   - Cuatro evaluadores independientes que implementan la clase base `BaseEvaluator`:
     - `MaintainabilityEvaluator`
     - `ComplexityArchitectureEvaluator`
     - `TestCoverageEvaluator`
     - `SecurityEvaluator`
   - Cada evaluador recibe el contexto del proyecto (`ProjectContext` con módulos parseados, manifiestos y configuración) y devuelve un `PillarRawResult` con métricas medidas y una lista de `Finding`.

4. **AI Semantic Analyzer (`ai`) — Opcional (`--ai`)**
   - Se activa únicamente cuando el usuario pasa `--ai` (o lo habilita en `.qeval.toml`) y dispone de credenciales configuradas: `GEMINI_API_KEY` para Gemini o, con `--ai-provider claude` / `[ai] provider = "claude"`, `ant auth login` o `ANTHROPIC_API_KEY` para Claude (`claude-opus-5-5` por defecto, salida JSON con esquema y *fallback* del servidor si el modelo declina).
   - **Privacidad y eficiencia de contexto:** No envía todo el repositorio indiscriminadamente. Envía un *bundle* compacto generado determinísticamente:
     - Resumen del grafo de dependencias (módulos centrales, ciclos, índices de inestabilidad).
     - Listado de abstracciones huérfanas y capas pass-through candidatas.
     - Fragmentos de los 10 *hotspots* de mayor complejidad o archivos más extensos.
   - Emite hallazgos estructurados (`OVER-AI`, `ARCH-AI`) usando salida JSON validada contra el esquema Pydantic de `Finding`.

5. **Scoring & Quality Gate Engine (`scoring`)**
   - Normaliza las métricas de cada pilar al rango `[0, 100]`.
   - Calcula el `Global Quality Score` ponderado y asigna la calificación (`A`–`F`).
   - Evalúa los *Hard Blockers* y umbrales de fallo para determinar el código de salida del proceso.

6. **Reporters (`reporters`)**
   - `TerminalReporter`: Salida visual enriquecida con `Rich` (tablas, barras de progreso/score, árbol de hotspots y panel de resumen).
   - `JsonReporter`: Documento JSON completo conforme al esquema `EvaluationReport` para consumo automático o dashboards.
   - `MarkdownReporter`: Reporte portátil ideal para comentarios en Pull Requests o auditorías documentadas.

---

## 3. Especificación Funcional de los 4 Pilares y sus Métricas

### Resumen de Pesos por Defecto

| Pilar | Identificador | Peso por Defecto | Enfoque Principal |
| :--- | :--- | :---: | :--- |
| Mantenibilidad | `maintainability` | 25% | Legibilidad, tamaño, DRY, tipado y documentación |
| Complejidad y Arquitectura | `complexity` | 30% | Ciclomática/cognitiva, acoplamiento, ciclos y sobre-ingeniería |
| Cobertura y Tests | `tests` | 20% | Cobertura de línea/rama, ratio estructural y calidad de aserciones |
| Seguridad | `security` | 25% | Secretos, patrones SAST, criptografía débil e higiene de config |

---

### Pilar 1: Mantenibilidad (`maintainability` — Peso: 25%)

Evalúa qué tan fácil es leer, modificar y extender el código base a largo plazo.

#### `MAINT-001` — Índice de Mantenibilidad (MI)
- **Definición:** Medida compuesta calculada por archivo y agregada como promedio ponderado por SLOC en todo el proyecto. Se adapta la fórmula clásica de Índice de Mantenibilidad normalizada a `[0, 100]`, utilizando el volumen aproximado de Halstead ($V$, basado en operadores y operandos o tokens totales del módulo), la Complejidad Ciclomática total ($CC$) y las líneas lógicas de código ($SLOC$):

$$MI_{raw} = 171 - 5.2 \cdot \ln(V) - 0.23 \cdot CC - 16.2 \cdot \ln(SLOC) + 50 \cdot \sin\left(\sqrt{2.4 \cdot perCM}\right)$$

$$MI_{norm} = \max\left(0, \min\left(100, MI_{raw}\right)\right)$$

donde $perCM$ es la fracción de líneas de comentario/docstring respecto al total de líneas ($0 \le perCM \le 1$).

- **Umbrales:**
  - Saludable: $MI_{norm} \ge 65$
  - `MEDIUM`: $40 \le MI_{norm} < 65$
  - `HIGH`: $MI_{norm} < 40$

#### `MAINT-002` — Tamaño de Archivos y Funciones (*God Files* & *Long Functions*)
- **Definición:** Detecta unidades monolíticas difíciles de razonar y mantener. Se mide en SLOC (excluyendo líneas en blanco y comentarios puros).
- **Umbrales:**
  - Archivo (*God File*): `MEDIUM` si `sloc > 400`, `HIGH` si `sloc > 800`.
  - Función/Método (*Long Function*): `MEDIUM` si `sloc > 50`, `HIGH` si `sloc > 100`.

#### `MAINT-003` — Duplicación de Código (Violación DRY: Clones Tipo 1 y Tipo 2)
- **Definición:** Porcentaje de líneas fuente que forman parte de clones exactos (Tipo 1) o clones estructurales con variables/parámetros renombrados (Tipo 2).
- **Algoritmo:**
  - **Tipo 1:** Normalización léxica de espacios en blanco y comentarios seguida de ventana deslizante de $W = 6$ líneas lógicas.
  - **Tipo 2 (AST/Token Canónico):** Sustitución de identificadores locales y literales numéricos en expresiones por marcadores canónicos (`$ID`, `$NUM`) preservando palabras clave y operadores, seguida de ventana deslizante de $W = 6$ líneas.
- **Métrica:** $Duplication\% = \frac{\text{Líneas únicas cubiertas por clones} \times 100}{\text{Total SLOC del proyecto}}$.
- **Umbrales:**
  - Saludable: $\le 5\%$
  - `MEDIUM`: $> 5\%$ y $\le 15\%$ (también genera hallazgo por cada bloque duplicado $\ge 10$ líneas).
  - `HIGH`: $> 15\%$

#### `MAINT-004` — Tipado y Documentación Pública
- **Definición:** Mide la claridad del contrato de las interfaces del código.
  - **Tipado:** En Python, proporción de parámetros y retornos de funciones con *type annotations* (excluyendo `self`/`cls`). En TypeScript, ausencia de uso explícito de `: any` o `as any`. En JS plano, presencia de `@param`/`@returns` en JSDoc.
  - **Documentación:** Proporción de clases, módulos y funciones públicas (sin prefijo `_`) que cuentan con docstring o bloque JSDoc.
- **Umbrales:**
  - Tipado saludable: $\ge 80\%$ (`LOW` si $< 60\%$, `MEDIUM` si $< 30\%$).
  - Documentación pública saludable: $\ge 60\%$ (`LOW` si $< 40\%$).

#### `MAINT-005` — Código Muerto (*Dead Code*)
- **Definición:** Detecta funciones, métodos privados y clases privadas (`_nombre`, excluyendo métodos mágicos `__...__` y funciones registradas mediante decoradores de framework) definidos en archivos `source` que no son referenciados ni invocados en ningún módulo `source` ni `test` del proyecto.
- **Desglose de Funciones Anidadas:** Las funciones factoría que definen sub-funciones internas complejas (`sloc >= 10` o `CC > 5`, p. ej. rutas FastAPI dentro de `crear_app`) reportan tanto la métrica agregada como cada sub-función anidada compleja individualmente.
- **Umbrales:**
  - Cada símbolo privado no referenciado genera un hallazgo `LOW` (`MAINT-005`).

#### `MAINT-006` — Modernización de Patrones, Lenguaje y SDKs (*Modern Code & SDK Idioms*)
- **Definición:** Audita si el código fuente sigue las recomendaciones e idiomas vigentes de Python 3.11–3.13+, JS/TS moderno y SDKs de referencia:
  - **Tipado legacy en Python 3.11+ (`LOW`):** importación de `List`, `Dict`, `Tuple`, `Set`, `FrozenSet`, `Optional` o `Union` desde `typing` en lugar de genéricos nativos (`list[...]`, `dict[...]`) y uniones PEP 604 (`X | Y`).
  - **APIs de fecha/hora deprecadas en Python 3.12+ (`MEDIUM`):** llamadas a `datetime.utcnow()` o `datetime.utcfromtimestamp()` en lugar de `datetime.now(timezone.utc)`.
  - **SDK Google Gemini deprecado (`HIGH`):** `import google.generativeai` o `from google import generativeai` en lugar del SDK actual `google-genai` (`from google import genai`).
  - **APIs de Pydantic v1 deprecadas en v2 (`MEDIUM`):** decoradores `@validator` / `@root_validator` o métodos `.parse_obj(...)` / `.from_orm(...)` frente a `@field_validator`, `@model_validator` y `.model_validate(...)`.
  - **Hooks FastAPI deprecados (`MEDIUM`):** decoradores `@app.on_event("startup"|"shutdown")` en lugar del context manager `lifespan`.
  - **Patrones JS/TS obsoletos (`LOW`):** declaraciones `var ` frente a `const`/`let`, y clonado profundo `JSON.parse(JSON.stringify(...))` frente a `structuredClone(...)`.

---

### Pilar 2: Complejidad, Sobre-Ingeniería y Acoplamiento Arquitectónico (`complexity` — Peso: 30%)

Evalúa tanto la complejidad algorítmica local como la salud estructural del diseño y la existencia de complejidad accidental (sobre-ingeniería).

#### `COMP-001` — Complejidad Ciclomática (McCabe)
- **Definición:** Número de caminos linealmente independientes a través de una función o método. Base $= 1$, sumando $+1$ por cada punto de bifurcación (`if`, `elif`, `for`, `while`, `except`/`catch`, `case`, operadores booleanos `and`/`or`/`&&`/`||`, ternarios).
- **Umbrales por función:**
  - Saludable: $\le 10$
  - `MEDIUM`: $11 - 20$
  - `HIGH`: $> 20$
  - `CRITICAL`: $> 35$

#### `COMP-002` — Complejidad Cognitiva y Profundidad de Anidamiento
- **Definición:** Penaliza estructuras que dificultan la comprensión mental del flujo de control:
  - Cada estructura anidada (`if`, `for`, `while`, `try`, `with`, callbacks anidados) suma `1 + nivel_anidamiento_actual` a la Complejidad Cognitiva de la función.
  - Se registra explícitamente la **profundidad máxima de anidamiento** (`max_nesting`) y el **número de parámetros** (`param_count`).
- **Umbrales:**
  - Complejidad Cognitiva: `MEDIUM` $> 15$, `HIGH` $> 25$.
  - Anidamiento máximo: `MEDIUM` si `max_nesting > 3`, `HIGH` si `max_nesting > 5`.
  - Exceso de parámetros (*Long Parameter List*): `LOW` si `param_count > 5`, `MEDIUM` si `param_count > 7`.

#### `COMP-003` — Baja Cohesión de Clase ($LCOM4$ / *God Class*)
- **Definición:** Calcula el número de componentes conexas ($LCOM4$) en el grafo bipartito de métodos no-dunder de una clase y sus accesos a atributos de instancia (`self.<attr>`), o llamadas mutuas entre métodos de la misma clase.
- **Umbrales:**
  - Se evalúa en clases con $\ge 6$ métodos no-dunder y $\ge 4$ atributos de instancia distintos.
  - Si $LCOM4 = 2$: `MEDIUM`; si $LCOM4 \ge 3$: `HIGH` (indica responsabilidades inconexas que deben dividirse en clases cohesivas).

#### Soporte Estructural Multi-Lenguaje (`Rust` y `Go` en `ARCH-*` / `OVER-001`)
- **Rust:** Extracción de `use crate::...`, `mod ...;`, definiciones `trait Name` e implementaciones `impl Trait for Struct` para alimentar el grafo de dependencias y detección de traits con 0 o 1 implementación (`OVER-001`).
- **Go:** Extracción de imports internos locales, `type Name interface` y `type Name struct`.

#### `ARCH-001` — Grafo de Dependencias y Acoplamiento Modular
- **Definición:** Se construye un grafo dirigido $G = (V, E)$ donde cada nodo $v \in V$ representa un módulo/archivo interno del proyecto y cada arista $(u, v) \in E$ representa un `import` / `require` interno resuelto. Para cada módulo se calcula:
  - **Acoplamiento Aferente ($C_a$):** Número de módulos internos que dependen de $v$ (grado de entrada).
  - **Acoplamiento Eferente ($C_e$):** Número de módulos internos de los que depende $v$ (grado de salida).
  - **Índice de Inestabilidad ($I$):**

$$I(v) = \begin{cases} 0 & \text{si } C_a + C_e = 0 \\ \frac{C_e}{C_a + C_e} & \text{en otro caso} \end{cases}$$

  - **Módulo *Hub / God Module*:** Nodo que concentra simultáneamente alta entrada y alta salida, rompiendo la separación de responsabilidades.
- **Umbrales:**
  - *God Module*: `HIGH` si $C_e > 12$ y $C_a > 5$ (o $C_e > \max(10, 0.35 \cdot |V|)$ en repositorios medianos).
  - Violación del Principio de Dependencias Estables (SDP): `MEDIUM` cuando un módulo muy estable ($I < 0.2$ y $C_a \ge 5$) importa directamente a un módulo altamente inestable ($I > 0.8$).

#### `ARCH-002` — Dependencias Circulares
- **Definición:** Detección de ciclos de importación entre módulos o paquetes usando el algoritmo de **Componentes Fuertemente Conexas (SCC) de Tarjan** sobre $G$.
- **Umbrales:**
  - Cualquier ciclo de longitud $\ge 2$ genera un hallazgo `HIGH` con la ruta exacta del ciclo (ej. `auth.py -> users.py -> orders.py -> auth.py`).
  - Se penaliza proporcionalmente al porcentaje de módulos atrapados en SCCs de tamaño $> 1$.

#### `ARCH-003` — Violación de Fronteras entre Capas (*Architectural Layer Boundaries*)
- **Definición:** Verifica que los módulos internos respeten la dirección de dependencias entre capas arquitectónicas:
  - **Regla por defecto:** Los módulos ubicados en `domain/` o `models/` no deben importar directamente de capas superiores (`api/`, `routes/`, `controllers/`, `views/`, `cli/`, `ui/`).
  - **Reglas declarativas en `.qeval.toml`:** Se pueden añadir reglas adicionales mediante `[[architecture.forbidden_imports]]` con `from_pattern` y `to_pattern`.
- **Umbrales:**
  - Cada arista de importación que cruce una frontera prohibida genera un hallazgo `HIGH` (`ARCH-003`).

#### `OVER-001` — Abstracciones Huérfanas (*Speculative Generality*)
- **Definición:** Heurística estática clave para detectar sobre-ingeniería. Identifica interfaces (`interface` en TS), protocolos (`typing.Protocol`) o clases base abstractas (`ABC`, `@abstractmethod`) en el proyecto cuyo número total de implementaciones o subclases concretas en todo el código fuente sea **0 o 1** (excluyendo archivos de test o librerías diseñadas explícitamente como SDK público si se marca `project_type = "library"` en `.qeval.toml`).
- **Umbrales:**
  - `MEDIUM` por cada abstracción con exactamente 1 implementación (indirección innecesaria).
  - `LOW` por abstracción con 0 implementaciones (código muerto especulativo).

#### `OVER-002` — Capas *Pass-Through* (*Middle-Man*) y Herencia Profunda
- **Definición:**
  - **Clase/Función *Pass-Through*:** Clases o módulos donde $\ge 80\%$ de sus métodos tienen una sola sentencia que delega directamente en un atributo interno o en otra función (`return self._service.do_x(...)`) sin validación, transformación de datos, manejo de errores ni composición adicional.
  - **Herencia Profunda (*Deep Inheritance Tree*):** Cadena de herencia dentro del proyecto con profundidad $> 3$ niveles.
- **Umbrales:**
  - *Pass-Through*: `MEDIUM` cuando una clase tiene $\ge 3$ métodos y $> 80\%$ de delegación trivial.
  - Herencia Profunda: `MEDIUM` si profundidad $= 4$, `HIGH` si profundidad $> 4$.

#### `OVER-003` — Fragmentación Excesiva e Índice de *Boilerplate*
- **Definición:** Detecta proyectos artificialmente sobre-fragmentados en decenas de archivos diminutos o sobrecargados de dependencias para poca lógica real:
  - **Micro-archivos:** Archivos fuente (excluyendo `__init__.py` e índices de re-exportación `index.ts`) con $< 15$ SLOC de lógica efectiva donde $> 60\%$ del archivo son líneas de `import`/configuración/boilerplate.
  - **Ratio de Dependencias Externas:** Cociente $\frac{\text{Dependencias en producción}}{\text{KLOC del proyecto}}$.
- **Umbrales:**
  - Si $> 30\%$ de los módulos del proyecto son micro-archivos triviales -> hallazgo `MEDIUM` de fragmentación excesiva.
  - Si el ratio supera 15 dependencias por cada 1,000 SLOC (en proyectos $> 300$ SLOC) -> alerta `LOW`/`MEDIUM` de sobre-dependencia.

#### `OVER-AI` — Análisis Semántico de Sobre-Ingeniería y Arquitectura (Opcional con `--ai`)
- **Definición:** Cuando el usuario habilita `--ai`, el analizador semántico evalúa los resúmenes estructurales y detecta anti-patrones no capturables por el AST:
  - Patrones GoF innecesarios (*AbstractFactory*, *Strategy*, *Repository*, *Observer*) aplicados sobre operaciones CRUD simples o casos de uso únicos.
  - Capas arquitectónicas redundantes (ej. DTO -> Entity -> ViewModel -> Mapper cuando todas son estructuras idénticas sin lógica de dominio).
  - Desconexión arquitectónica (lógica de negocio mezclada con controladores HTTP o capa de persistencia).
- **Nota:** Los hallazgos `OVER-AI` incluyen justificación textual, nivel de confianza y se etiquetan explícitamente como `[AI]` en los reportes.

---

### Pilar 3: Cobertura y Calidad de Tests (`tests` — Peso: 20%)

Evalúa no solo cuánto código está cubierto, sino si los tests realmente verifican comportamiento.

#### `TEST-001` — Cobertura de Línea y Rama (Ingesta y Ejecución)
- **Definición:**
  - **Modo Pasivo (por defecto):** Busca automáticamente reportes estándar en el repositorio (`coverage.xml` / Cobertura, `.coverage`, `coverage.json`, `lcov.info`, `coverage/coverage-summary.json`).
  - **Modo Activo (`--run-tests`):** Ejecuta el runner detectado (`pytest --cov` o `vitest/jest --coverage`) en un subproceso controlado para generar métricas frescas antes de evaluar. El subproceso no recibe stdin, se ejecuta con `CI=1` y se detiene (con todo su grupo de procesos) pasados `[tests] timeout_seconds` (600 s por defecto); `[tests] command` sustituye al runner detectado. Un *timeout* se trata como tests no ejecutados (en `qeval check`, sin `TEST-008`).
- **Umbrales:**
  - Cobertura de líneas saludable: $\ge 80\%$
  - `MEDIUM`: $50\% \le \text{Cobertura} < 80\%$
  - `HIGH`: $< 50\%$
  - `CRITICAL` (Hard Blocker opcional): $< \text{min\_coverage}$ configurado en `.qeval.toml`.

#### `TEST-002` — Cobertura Estructural y Ratio *Test-to-Code* (Fallback Estático)
- **Definición:** Si no existe reporte de cobertura ni se pasa `--run-tests`, `qeval` no falla silenciosamente ni otorga un 100% ficticio; activa la evaluación estructural estática:
  - **Ratio de Tests:** $R_{test} = \frac{\text{Total SLOC en archivos test}}{\text{Total SLOC en archivos source}}$ (objetivo saludable $\ge 0.5$).
  - **Mapeo Módulo-a-Test:** Porcentaje de módulos fuente que tienen un archivo de test asociado (por convención de nombres `test_<mod>.py`, `<mod>_test.py`, `<mod>.test.ts`, `<mod>.spec.js`, o por detección de imports directos del módulo fuente desde la carpeta de tests).
- **Penalización por incertidumbre:** En ausencia de reporte real de cobertura, la puntuación máxima alcanzable en el pilar `tests` queda acotada a un tope de **75/100** (y se emite un aviso `INFO` recomendando aportar reporte o usar `--run-tests`).

#### `TEST-003` — Densidad de Aserciones y *Test Smells*
- **Definición:** Evalúa la calidad real de la suite de tests analizando el AST/código de los archivos de test:
  - **Tests Fantasma (*Assertionless Tests*):** Funciones de test (`def test_*`, `it(...)`, `test(...)`) con **0 aserciones efectivas**.
  - **Aserciones Tautológicas (*Weak Assertions*):** Aserciones triviales como `assert True` o `expect(true).toBe(true)` no cuentan como aserciones efectivas y disparan un smell.
  - **Esperas Bloqueantes (*Flaky/Slow Tests*):** Llamadas explícitas a `time.sleep(...)` dentro de funciones de test.
  - **Tests Deshabilitados:** Ratio de tests marcados como `skip`, `xfail`, `it.skip`, `xit`, `describe.skip`.
  - **Abuso de Mocks (*Over-mocking*):** Tests con $> 5$ decoradores `@patch` / llamadas `vi.mock` / `jest.mock`.
- **Umbrales:**
  - Cada test fantasma genera un hallazgo `MEDIUM` (o `HIGH` si $> 15\%$ de los tests no tienen aserciones).
  - Aserciones tautológicas o `time.sleep()` en tests -> `LOW`.
  - Tests deshabilitados $> 10\%$ -> `LOW`/`MEDIUM`.

#### `TEST-004` — *Hotspot Coverage* (Cruce Cobertura por Archivo × Complejidad)
- **Definición:** Cuando existe reporte de cobertura (`coverage.xml`, `lcov.info` o `coverage.json`) con desglose por archivo, cruza el porcentaje de cobertura de cada módulo con las funciones complejas (`COMP-001` con `CC > 10`) definidas en él.
- **Umbrales:**
  - Función con `CC > 10` dentro de un módulo cuya cobertura de líneas sea $< 40\%$ -> `HIGH` (`TEST-004`).
  - Función con `CC > 10` dentro de un módulo cuya cobertura sea $\ge 40\%$ y $< 60\%$ -> `MEDIUM` (`TEST-004`).

#### `TEST-005` — Pirámide de Testing y Clasificación por Nivel (`unit`, `integration`, `e2e`, `uat_bdd`)
- **Definición:** Clasifica cada módulo de test (`ParsedModule.test_kind`) en cuatro niveles de la pirámide mediante heurística determinista de rutas, convenciones y librerías importadas/invocadas:
  1. **`uat_bdd` (Usuario / BDD / Aceptación):** Archivos Gherkin `.feature` (con bloques `Scenario:`/`Escenario:` y pasos `Then`/`Entonces` contados como aserciones), rutas/nombres con `uat`, `bdd`, `features`, `acceptance`, `user_journey`, o frameworks BDD (`pytest_bdd`, `behave`, `cucumber`, `@given`/`@when`/`@then`).
  2. **`e2e` (End-to-End):** Rutas/nombres con `e2e`, `end2end`, `cypress`, `playwright`, `selenium`, `puppeteer`, `webdriver`, o automatización de navegador (`playwright`, `cypress`, `selenium`, `puppeteer`, `cy.visit`, `page.goto`).
  3. **`integration` (Integración / Contrato / API):** Rutas/nombres con `integration`, `edge_cases`, `contract`, `api_test`, o uso de clientes HTTP/DB/contenedores/subprocesos/pipelines (`TestClient`, `AsyncClient`, `httpx`, `testcontainers`, `sqlite3`, `sqlalchemy`, `psycopg`, `CliRunner`).
  4. **`unit` (Unitarios):** Tests aislados sin dependencias ni harnesses E2E, de integración o BDD.
- **Umbrales y Hallazgos:**
  - **Pirámide Invertida (*Ice-Cream Cone*):** Con $\ge 3$ tests totales, si el porcentaje de tests unitarios es $< 30\%$ -> `MEDIUM` (`TEST-005`).
  - **Test E2E / UAT o Integración Sobre-Mockeado:** Un test `e2e`/`uat_bdd` con $\ge 2$ mocks, o un test `integration` con $\ge 4$ mocks -> `MEDIUM` (`TEST-005`).
  - **Monocultura Unitaria (Ausencia de Integración / E2E / UAT):** En aplicaciones (`project.type == "application"`) con $\ge 500$ SLOC fuente y $\ge 5$ tests donde el $100\%$ son unitarios ($0$ `integration`, $0$ `e2e`, $0$ `uat_bdd`) -> `LOW` (`TEST-005`).

---

### Pilar 4: Seguridad (`security` — Peso: 25%)

Evalúa vulnerabilidades estáticas, exposición de credenciales y malas prácticas de configuración.

#### `SEC-001` — Detección de Secretos y Credenciales Hardcodeadas
- **Definición:** Escaneo sobre todo el código fuente y configuraciones rastreadas mediante dos técnicas combinadas:
  1. **Firmas Regex Específicas:** Claves AWS (`AKIA...`), Google Cloud / Gemini (`AIza...`), GitHub (`ghp_...`, `github_pat_...`), tokens Slack/Stripe, cabeceras de claves privadas (`-----BEGIN .* PRIVATE KEY-----`), URLs con credenciales embebidas (`postgres://user:pass@...`), tokens JWT literales.
  2. **Entropía de Shannon:** Para asignaciones a variables sospechosas (`api_key`, `secret`, `token`, `password`, `passwd`, `auth`, `private_key`), calcula la entropía de Shannon $H(X)$ de la cadena literal:

$$H(X) = -\sum_{i} p(x_i) \log_2 p(x_i)$$

  Si longitud $\ge 16$ y $H(X) > 3.8$ (y no es un placeholder evidente como `changeme`, `your_api_key_here`, `example`, o variable de entorno), se reporta como posible secreto.
  3. **Exposición de archivos sensibles:** Detecta si archivos como `.env`, `*.pem`, `*.key`, `credentials.json` existen en el árbol sin estar listados en `.gitignore`.
- **Severidad:** `CRITICAL` para firmas confirmadas o claves privadas; `HIGH` para asignaciones de alta entropía; `CRITICAL` para `.env` no ignorado; `LOW` para una URL con credenciales hacia un servidor local o interno (`localhost`, `127.*`, `host.docker.internal`, nombre sin dominio) en un archivo de entorno de pruebas (`.env.test*`, `.env.testing*`, `.env.ci*`, `.env.e2e*`). Los literales con espacios que acaban en puntuación (mensajes) no cuentan como asignación de alta entropía. (Soporta supresión explícita con comentario `# qeval:ignore SEC-001`).

#### `SEC-002` — Patrones de Inyección y Ejecución Peligrosa (SAST + Taint Tracking)
- **Definición:** Análisis basado en AST (Python) con **taint tracking intra-procedural** y patrones contextuales (JS/TS y genérico) para detectar sumideros peligrosos (*dangerous sinks*):
  - **Ejecución de Código / Comandos (`CRITICAL`/`HIGH`):** `eval(...)`, `exec(...)`, `subprocess.run(..., shell=True)`, `os.system(...)`, `child_process.exec(...)` cuando recibe variables no constantes o variables locales contaminadas (*tainted*).
  - **Deserialización Insegura (`HIGH`):** `pickle.loads(...)`, `marshal.loads(...)`, `yaml.load(...)` sin `SafeLoader`.
  - **Inyección SQL (`CRITICAL`/`HIGH`):** F-strings, concatenación `+` o `.format()` dentro de `.execute(...)`/`.query(...)` **o asignadas a una variable local** (`sql = f"SELECT ... {x}"`) pasada posteriormente a `.execute(sql)`.
  - **XML Inseguro / XXE (`MEDIUM`):** Uso de `xml.etree.ElementTree.fromstring` o `.parse` en código productivo en lugar de `defusedxml`.
  - **Zip/Tar Slip (`HIGH`):** Uso de `tarfile.extractall()` sin parámetro `filter=` o `zipfile.extractall()` sin validación de rutas.
  - **XSS / DOM Injection (`HIGH`):** `dangerouslySetInnerHTML`, `.innerHTML =`, `document.write(...)` en JS/TS.

#### `SEC-003` — Criptografía y Aleatoriedad Débil
- **Definición:**
  - Uso de algoritmos hash rotos en contexto no-checksum (`hashlib.md5`, `hashlib.sha1`, `crypto.createHash('md5')`). -> `MEDIUM`.
  - Generadores pseudoaleatorios no criptográficos (`random.choice`, `random.randint`, `Math.random()`) cerca de nombres de variables relacionados con tokens, sesiones, contraseñas o IDs secretos. -> `MEDIUM`.
  - Desactivación explícita de validación TLS/SSL (`verify=False` en `requests`/`httpx`, `rejectUnauthorized: false` en Node, `ssl._create_unverified_context`). -> `HIGH`.

#### `SEC-004` — Higiene de Dependencias y Configuración Insegura
- **Definición:**
  - **Configuración productiva peligrosa:** `DEBUG = True` en settings fuera de test/local, `CORS` con `allow_origins=["*"]` combinado con credenciales (`allow_credentials=True`). -> `MEDIUM`/`HIGH`.
  - **Uso de `assert` en código de producción:** Sentencias `assert` en archivos `source` (se omiten al ejecutar Python con `-O`). -> `LOW`.
  - **Dependencias sin versión fijada:** En `requirements.txt`, `pyproject.toml` o `package.json`, uso de `*`, `latest` o dependencias sin restricción de versión superior/rango. -> `LOW`.

#### `SEC-005` — Vulnerabilidades Conocidas en Dependencias (SCA Local y *Live* OSV.dev)
- **Definición:**
  - **Modo Offline (por defecto):** Inspecciona las versiones exactas o acotadas declaradas en `requirements.txt`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` y `Cargo.lock` contra una base local integrada de rangos vulnerables conocidos (ej. `pyyaml < 5.4`, `urllib3 < 1.26.19`, `requests < 2.32.0`, `jinja2 < 3.1.4`, `cryptography < 42.0.0`, `lodash < 4.17.21`, `axios < 1.6.0`).
  - **Modo Live OSV (`--live-vulns`):** Envía una consulta batch `POST https://api.osv.dev/v1/querybatch` multi-ecosistema (`PyPI`, `npm`, `crates.io`) con caché local JSON (TTL 24 horas en `~/.cache/qeval/osv_cache.json`) y fallback automático a la base offline si no hay conectividad (salvo `--strict-tools`).
- **Umbrales:**
  - Dependencia dentro de rango vulnerable o con aviso CVE/GHSA/RUSTSEC activo -> `HIGH` (o `CRITICAL` si OSV indica severidad `CRITICAL`) (`SEC-005`).

---

## 4. Modelo Matemático de Scoring y Quality Gates

### 4.1 Cálculo de Puntuación por Pilar (`[0, 100]`)

Cada pilar parte de una puntuación base compuesta por dos componentes: **Métricas Continuas (60% del pilar)** y **Penalización por Hallazgos (40% del pilar)**, salvo excepciones de seguridad crítica.

1. **Score Base de Métricas ($S_{metrics} \in [0, 100]$):**
   Cada métrica numérica del pilar se normaliza mediante interpolación lineal acotada entre su umbral óptimo ($T_{opt}$, vale 100) y su umbral crítico ($T_{crit}$, vale 0):

$$S_m = 100 \cdot \text{clamp}\left(\frac{T_{crit} - v}{T_{crit} - T_{opt}}, 0, 1\right)$$

2. **Penalización Normalizada por Densidad de Hallazgos ($P_{findings}$):**
   Para evitar que un repositorio grande sea penalizado injustamente frente a uno diminuto, la penalización por hallazgos `HIGH`, `MEDIUM` y `LOW` se pondera respecto al tamaño del código base en miles de líneas lógicas ($KLOC = \max(0.5, \text{Total SLOC} / 1000)$):

$$P_{findings} = \min\left(100,\; 25 \cdot N_{CRITICAL} + \frac{10 \cdot N_{HIGH} + 4 \cdot N_{MEDIUM} + 1 \cdot N_{LOW}}{KLOC^{0.7}}\right)$$

   *Nota:* Los hallazgos `CRITICAL` nunca se diluyen por $KLOC$ (penalizan 25 puntos directos cada uno).

3. **Score Final del Pilar ($S_p$):**

$$S_p = \max\left(0, \min\left(100,\; 0.6 \cdot S_{metrics} + 0.4 \cdot (100 - P_{findings})\right)\right)$$

   - **Caso especial `security`:** Si no existen métricas continuas, $S_{security} = \max(0, 100 - P_{findings\_sec})$, donde un único secreto confirmado o inyección SQL `CRITICAL` aplica al menos $-30$ puntos y marca el pilar en estado crítico.
   - **Caso especial `tests` (Sin reporte de cobertura):** Se aplica el techo máximo de $75.0$ sobre $S_{tests}$.

### 4.2 Global Quality Score y Calificación

El `Global Quality Score` ($S_{global}$) es la media ponderada de los 4 pilares (con pesos configurables que deben sumar `1.0`):

$$S_{global} = w_{maint} \cdot S_{maint} + w_{comp} \cdot S_{comp} + w_{tests} \cdot S_{tests} + w_{sec} \cdot S_{sec}$$

| Rango de Score | Grado | Interpretación |
| :---: | :---: | :--- |
| `90.0 - 100.0` | **A** | Excelente: código limpio, modular, bien testeado y seguro |
| `80.0 - 89.9` | **B** | Bueno: mantenible, con deuda técnica menor y localizada |
| `65.0 - 79.9` | **C** | Aceptable con reservas: presenta focos de complejidad, acoplamiento o falta de cobertura |
| `50.0 - 64.9` | **D** | Deficiente: alto riesgo de regresión, sobre-ingeniería o vulnerabilidades activas |
| `0.0 - 49.9` | **F** | Crítico: requiere refactorización estructural o remediación de seguridad inmediata |

### 4.3 Modelo de Deuda Técnica (SQALE Principal + Interés por Git Churn)

De forma complementaria al `Global Quality Score`, `qeval` cuantifica la deuda técnica en tiempo de remediación (*SQALE / Technical Debt Principal*), su ratio frente al esfuerzo total de construcción (*TDR*) y el riesgo vivo de modificación (*Git Churn Interest*) mediante `src/qeval/debt.py`:

1. **Principal de Deuda (`SQALE Remediation Effort`):**
   Cada hallazgo detectado $f$ suma un esfuerzo estimado en minutos según su regla base $B(\text{rule\_id})$ y un multiplicador de severidad $M(\text{severity}) \in \{\text{CRITICAL}: 2.0,\; \text{HIGH}: 1.25,\; \text{MEDIUM}: 1.0,\; \text{LOW}: 0.6,\; \text{INFO}: 0.25\}$:

$$\text{Debt}_{\min} = \sum_{f} \text{round}\big(B(f.\text{rule\_id}) \cdot M(f.\text{severity})\big), \qquad \text{Debt}_{\text{hours}} = \frac{\text{Debt}_{\min}}{60}, \qquad \text{Debt}_{\text{days}} = \frac{\text{Debt}_{\text{hours}}}{8}$$

2. **Ratio de Deuda Técnica (`TDR%`) y Rating SQALE (`A`–`E`):**
   Tomando un coste de desarrollo de referencia de $10.0\;\text{min/SLOC}$ sobre el código de producción ($\text{Dev}_{\min} = \max(60.0,\; \text{Source SLOC} \times 10.0)$):

$$\text{TDR\%} = \frac{\text{Debt}_{\min}}{\text{Dev}_{\min}} \times 100$$

| Rango de `TDR%` | Rating SQALE | Estado |
| :---: | :---: | :--- |
| `<= 5.0%` | **A** | Deuda controlada |
| `5.1% - 10.0%` | **B** | Deuda manejable |
| `10.1% - 20.0%` | **C** | Requiere plan de amortización |
| `20.1% - 50.0%` | **D** | Alto coste de mantenimiento |
| `> 50.0%` | **E** | Quiebra técnica / reescritura parcial |

3. **Interés por Git Churn (`Hotspots`):**
   Si el repositorio dispone de historial Git, `qeval` ejecuta `git log --since=180.days --name-only --pretty=format:` (sin shell, fallback seguro a `commits_180d = 0` si no hay repositorio Git) para contar cuántos commits modificaron cada archivo en los últimos 180 días y prioriza los archivos reales (`file_path != "."`) por su puntuación de interés:

$$\text{InterestScore}(file) = \text{Debt}_{\min}(file) \times (1 + \text{commits}_{180d}(file))$$

### 4.4 Quality Gates y Códigos de Salida (Exit Codes)

El comando `qeval scan` evalúa las condiciones de Quality Gate al finalizar:

| Condición | Comportamiento por defecto | Código de Salida |
| :--- | :--- | :---: |
| Todo supera los umbrales y sin *Hard Blockers* | **PASS** | `0` |
| Fallo de Quality Gate (`S_global < fail_under`, pilar por debajo de su mínimo, o presencia de un hallazgo `CRITICAL` bloqueante) | **FAIL** | `1` |
| Error de configuración, ruta inexistente o argumento inválido | **CONFIG/CLI ERROR** | `2` |
| Fallo en ejecución de tests (`--run-tests`) o error de proveedor IA (`--ai`) cuando `--strict-tools` está activo | **TOOL ERROR** | `3` |

**Hard Blockers por defecto:**
- Cualquier hallazgo `CRITICAL` en el pilar `security` (`SEC-001` o `SEC-002`) provoca fallo del Quality Gate (`exit code 1`) incluso si $S_{global} \ge 80$. (Configurable mediante `fail_on_critical_security = false` en `.qeval.toml`).

---

## 5. Contrato de Interfaz CLI (`qeval`) y Configuración

### 5.1 Comandos y Flags

#### `qeval scan [PATH]`
Ejecuta el análisis completo sobre `PATH` (por defecto `.`).

| Flag | Tipo | Default | Descripción |
| :--- | :--- | :--- | :--- |
| `--config`, `-c` | `Path` | `.qeval.toml` | Ruta a archivo de configuración personalizado |
| `--format`, `-f` | `terminal \| json \| markdown` | `terminal` | Formato de salida principal |
| `--output`, `-o` | `Path` | `None` | Guardar reporte en archivo (ej. `report.json` o `REPORT.md`) |
| `--pillars`, `-p` | `list[str]` | todos | Subconjunto a evaluar (`maintainability,complexity,tests,security`) |
| `--fail-under` | `float` | `65.0` | Puntuación global mínima para retornar exit code `0` |
| `--coverage-file` | `Path` | auto | Ruta explícita a `coverage.xml` o `lcov.info` |
| `--run-tests` | `bool` | `False` | Ejecuta el runner de tests del proyecto para obtener cobertura real |
| `--ai` | `bool` | `False` | Activa el análisis semántico opcional de arquitectura/sobre-ingeniería |
| `--ai-provider` | `str` | `gemini` | Proveedor de `--ai`: `gemini` o `claude` |
| `--ai-model` | `str` | `gemini-4-hydrogen` / `claude-opus-5-5` | Modelo para `--ai` (por defecto el del proveedor; un modelo `claude-*` selecciona Claude) |
| `--live-vulns` | `bool` | `False` | Consulta vulnerabilidades CVE/GHSA en tiempo real vía API OSV.dev (con caché local de 24h) |
| `--verbose`, `-v` | `bool` | `False` | Muestra todos los hallazgos (`LOW` e `INFO` incluidos) en terminal |
| `--no-gate` | `bool` | `False` | Devuelve siempre exit code `0` aunque falle el Quality Gate (útil para auditoría inicial) |

#### `qeval check [PATH]` (`v0.4.0`)
Verificación diferencial contra una base git (`--base`, por defecto `HEAD`; para ramas se usa el `merge-base`). Analiza base y árbol de trabajo con la misma configuración (la de la base salvo `--trust-head-config`), sin cobertura ni `--ai`, y falla (`exit 1`) por hallazgos nuevos o empeorados (huella: regla, ruta con renombrados, título y mensaje con números enmascarados) y por señales `TAMPER-*` con severidad `>= --fail-on` (`high` por defecto). Mide además la cobertura de las líneas cambiadas (`TEST-007`, ver Escenario 19) con el reporte por línea más reciente, o ejecutando la suite con `--run-tests` (`TEST-008` si falla); `--coverage PATH` fija el reporte y `--no-coverage` lo desactiva. `--hook` implementa el protocolo *Stop hook* de Claude Code (stdin JSON, `exit 2` + stderr para bloquear, respeta `stop_hook_active`). Salidas `terminal` y `json`.

#### `qeval init [PATH]`
Genera un archivo `.qeval.toml` inicial detectando automáticamente el tipo de proyecto, lenguajes y herramientas de test presentes.

#### `qeval rules`
Muestra el catálogo completo de reglas (`MAINT-*`, `COMP-*`, `ARCH-*`, `OVER-*`, `TEST-*`, `SEC-*`), sus severidades por defecto y umbrales. Soporta `--pillar` y `--format json`.

#### `qeval explain <RULE_ID>`
Imprime la definición detallada, fórmula/heurística de detección, ejemplo de antipatrón (*Bad*) y ejemplo de refactorización recomendada (*Good*) para una regla específica (ej. `qeval explain OVER-001`).

---

### 5.2 Archivo de Configuración (`.qeval.toml`)

```toml
[project]
name = "mi-aplicacion"
type = "application" # "application" | "library" (ajusta reglas como OVER-001)
languages = ["auto"] # o explícito: ["python", "typescript"]

[scan]
exclude = [
  "migrations/**",
  "scripts/legacy/**",
  "*.generated.ts"
]
ignore_rules = ["MAINT-004"] # reglas desactivadas globalmente
skip_generated = true        # omite el código con cabecera de generado (por defecto)

[weights]
maintainability = 0.25
complexity = 0.30
tests = 0.20
security = 0.25

[quality_gate]
fail_under = 70.0
fail_on_critical_security = true
min_pillar_scores = { security = 75.0, tests = 50.0 }
fail_on_any_critical = true                               # v0.4.0
blocking_rules = ["AGENT-001", "AGENT-002", "AGENT-003"]  # v0.4.0: HIGH+ bloquea el gate
min_diff_coverage = 80.0                                  # v0.4.0: qeval check, cobertura de líneas cambiadas
require_diff_coverage = false                             # v0.4.0: exigir reporte reciente (o --run-tests)

[thresholds.maintainability]
max_file_sloc = 400
max_function_sloc = 50
max_duplication_pct = 8.0

[thresholds.complexity]
max_cyclomatic = 12
max_cognitive = 18
max_nesting_depth = 3
max_afferent_efferent_hub = 12
max_inheritance_depth = 3

[thresholds.tests]
min_line_coverage = 75.0
min_test_to_code_ratio = 0.5
coverage_paths = ["coverage.xml", "coverage/lcov.info"]

[tests]                        # runner de --run-tests
# command = ["pnpm", "--filter", "api", "test", "--", "--coverage"]   # por defecto se detecta
timeout_seconds = 600

[ai]
enabled = false
provider = "gemini"            # "gemini" | "claude"
model = "gemini-4-hydrogen"
max_hotspots = 10
```

**Supresión inline:** Los desarrolladores pueden silenciar falsos positivos puntuales mediante comentarios en la línea afectada o la línea inmediatamente anterior:
- Python: `# qeval:ignore SEC-001 -- token de prueba unitaria`
- JS/TS: `// qeval:ignore COMP-001`

---

### 5.3 Contrato de Datos de Salida (Esquema Pydantic / JSON)

```json
{
  "schema_version": "1.0.0",
  "tool_version": "0.1.0",
  "timestamp": "2026-11-20T16:40:00Z",
  "project": {
    "name": "mi-aplicacion",
    "root_path": "/ruta/al/proyecto",
    "languages": ["python", "typescript"],
    "files_scanned": {
      "source": 42,
      "test": 18,
      "config": 4
    },
    "total_sloc": 6420,
    "test_sloc": 3410
  },
  "summary": {
    "global_score": 76.4,
    "grade": "C",
    "quality_gate_passed": true,
    "gate_failures": [],
    "counts_by_severity": {
      "CRITICAL": 0,
      "HIGH": 3,
      "MEDIUM": 9,
      "LOW": 14,
      "INFO": 2
    }
  },
  "pillars": {
    "maintainability": {
      "score": 82.5,
      "weight": 0.25,
      "metrics": [
        { "id": "MAINT-001", "name": "Maintainability Index", "value": 74.2, "unit": "index", "status": "PASS" },
        { "id": "MAINT-003", "name": "Code Duplication", "value": 4.1, "unit": "%", "status": "PASS" }
      ],
      "findings": []
    },
    "complexity": {
      "score": 68.0,
      "weight": 0.30,
      "metrics": [
        { "id": "COMP-001", "name": "Max Cyclomatic Complexity", "value": 24, "unit": "paths", "status": "FAIL" },
        { "id": "ARCH-002", "name": "Circular Dependency Cycles", "value": 1, "unit": "cycles", "status": "FAIL" }
      ],
      "dependency_graph": {
        "total_modules": 42,
        "total_edges": 118,
        "circular_cycles": [["src/services/auth.py", "src/services/user.py"]],
        "hub_modules": [{ "module": "src/core/container.py", "ca": 14, "ce": 16, "instability": 0.53 }]
      },
      "findings": [
        {
          "rule_id": "OVER-001",
          "pillar": "complexity",
          "severity": "MEDIUM",
          "title": "Abstracción con una única implementación",
          "message": "La interfaz 'IPaymentGateway' solo es implementada por 'StripeGateway'.",
          "file_path": "src/domain/ports/payment_gateway.py",
          "line_start": 8,
          "line_end": 22,
          "measured_value": 1,
          "threshold": 2,
          "recommendation": "Evalúa usar directamente la clase concreta o un Protocol ligero hasta que exista una segunda implementación real.",
          "source": "static"
        }
      ]
    },
    "tests": {
      "score": 71.0,
      "weight": 0.20,
      "coverage_mode": "execution_report",
      "metrics": [],
      "findings": []
    },
    "security": {
      "score": 88.0,
      "weight": 0.25,
      "metrics": [],
      "findings": []
    }
  }
}
```

---

### 5.4 Mockup Visual del Reporte en Terminal (`Rich`)

```text
╭────────────────────────── qeval · Code Quality Report ──────────────────────────╮
│ Proyecto: mi-aplicacion (/Users/dev/mi-app)                                     │
│ Lenguajes: Python (82%), TypeScript (18%) · 42 archivos fuente · 6,420 SLOC     │
│ Quality Gate: PASSED (Score >= 65.0, sin bloqueadores críticos)                 │
╰─────────────────────────────────────────────────────────────────────────────────╯

  GLOBAL QUALITY SCORE:  76.4 / 100   [ Grado: C ]   ███████████████░░░░░

╭─ Desglose por Pilares ──────────────────────────────────────────────────────────╮
│ Pilar                       Peso    Score   Estado   Crit  High  Med   Low      │
│ ─────────────────────────────────────────────────────────────────────────────── │
│ Mantenibilidad              25%     82.5    PASS        0     0    2     5      │
│ Complejidad y Arquitectura  30%     68.0    WARN        0     2    4     3      │
│ Cobertura y Tests           20%     71.0    PASS        0     0    2     4      │
│ Seguridad                   25%     88.0    PASS        0     1    1     2      │
╰─────────────────────────────────────────────────────────────────────────────────╯

╭─ Top Hallazgos Prioritarios (Mostrando CRITICAL / HIGH y Arquitectura) ─────────╮
│ [HIGH] ARCH-002  Dependencia circular detectada (2 módulos)                     │
│   └─ src/services/auth.py <-> src/services/user.py                              │
│   └─ Fix: Extrae los tipos compartidos o invierte la dependencia con eventos.   │
│                                                                                 │
│ [HIGH] SEC-002   Posible SQL Injection mediante f-string en execute()           │
│   └─ src/repos/order_repo.py:47                                                 │
│   └─ Fix: Utiliza consultas parametrizadas (cursor.execute(sql, (param,))).     │
│                                                                                 │
│ [HIGH] COMP-001  Complejidad ciclomática crítica (CC=24 > 20)                   │
│   └─ src/engine/pricing.py:112 (calculate_discount_matrix)                      │
│   └─ Fix: Divide en funciones puras por regla o usa una tabla de decisión.      │
│                                                                                 │
│ [MED]  OVER-001  Abstracción especulativa (1 sola implementación)               │
│   └─ src/domain/ports/payment_gateway.py:8 (IPaymentGateway -> StripeGateway)   │
╰─────────────────────────────────────────────────────────────────────────────────╯
Tip: Ejecuta `qeval scan --ai` para auditoría semántica de sobre-ingeniería o `-v` para ver los 26 hallazgos.
```

---

## 6. Criterios de Aceptación (Given / When / Then)

### Escenario 1: Detección de Sobre-Ingeniería y Dependencias Circulares
- **Given** un proyecto Python con una clase abstracta `AbstractRepo(ABC)` implementada únicamente por `PostgresRepo`, una clase `UserServiceWrapper` donde 4 de 4 métodos solo llaman a `self._svc.*`, y un ciclo de importación `a.py -> b.py -> a.py`.
- **When** el usuario ejecuta `qeval scan . --format json`.
- **Then** el reporte JSON debe incluir:
  - Hallazgo `OVER-001` sobre `AbstractRepo` con `measured_value == 1`.
  - Hallazgo `OVER-002` sobre `UserServiceWrapper` identificándolo como capa *pass-through*.
  - Hallazgo `ARCH-002` con el ciclo `["a.py", "b.py"]` en `dependency_graph.circular_cycles`.

### Escenario 2: Acoplamiento Arquitectónico (*God Module*)
- **Given** un módulo `core/utils.py` que es importado por 15 archivos ($C_a = 15$) y a su vez importa a 14 módulos internos ($C_e = 14$).
- **When** el usuario ejecuta `qeval scan .`.
- **Then** el módulo aparece listado en `dependency_graph.hub_modules` con su índice de inestabilidad $I \approx 0.48$ y se emite un hallazgo `ARCH-001` de severidad `HIGH`.

### Escenario 3: Cobertura sin Reporte Previo vs. Con Reporte (`coverage.xml`)
- **Given** un proyecto con 1,000 SLOC de código fuente y 600 SLOC de tests (con 1 test sin aserciones), pero sin archivo `coverage.xml` ni flag `--run-tests`.
- **When** el usuario ejecuta `qeval scan .`.
- **Then** `coverage_mode` es `"static_heuristic"`, el score del pilar `tests` queda acotado a $\le 75.0$, se reporta el hallazgo `TEST-003` sobre el test sin aserciones y se muestra un aviso `INFO` sugiriendo generar cobertura real.
- **When** se añade un `coverage.xml` válido con 88% de cobertura de líneas y se vuelve a ejecutar `qeval scan .`.
- **Then** `coverage_mode` cambia a `"execution_report"`, se elimina el techo de 75.0 y la métrica `TEST-001` refleja `88.0%`.

### Escenario 4: Bloqueo por Seguridad Crítica (Quality Gate Hard Blocker)
- **Given** un proyecto impecable (score global 92.0) que contiene una cadena con formato `AKIAIOSFODNN7EXAMPLE` en `src/config.py`.
- **When** el usuario ejecuta `qeval scan . --fail-under 70`.
- **Then** se detecta `SEC-001` con severidad `CRITICAL`, `summary.quality_gate_passed` es `false` por *Hard Blocker*, y el proceso finaliza con código de salida `1`.
- **When** el desarrollador añade `# qeval:ignore SEC-001` en esa línea y re-ejecuta `qeval scan .`.
- **Then** el hallazgo se omite y el proceso finaliza con código de salida `0`.

### Escenario 5: Análisis Semántico Híbrido Opcional (`--ai`)
- **Given** un proyecto con credenciales de IA configuradas (`GEMINI_API_KEY`, o `ant auth login` / `ANTHROPIC_API_KEY` con `--ai-provider claude`) y un patrón Factory sobre-complicado para instanciar una sola clase de configuración.
- **When** el usuario ejecuta `qeval scan . --ai`.
- **Then** los cuatro evaluadores deterministas se ejecutan primero, se envía únicamente el resumen estructural y hotspots al `AI Semantic Analyzer`, y los hallazgos adicionales devueltos aparecen etiquetados con `source: "ai"` y regla `OVER-AI`.
- **When** el usuario ejecuta `qeval scan .` sin `--ai`.
- **Then** no se realiza ninguna petición de red externa.

### Escenario 6: Soporte Multi-Lenguaje (JS/TS + Python)
- **Given** un repositorio monorepo con un backend en Python (`backend/`) y un frontend en TypeScript (`frontend/`).
- **When** el usuario ejecuta `qeval scan .`.
- **Then** el escáner detecta ambos lenguajes, calcula complejidad ciclomática, grafos de importación internos y patrones de seguridad (`innerHTML` en TS, `eval` en Python) de forma unificada en un solo reporte.

### Escenario 7: Taint Tracking, XML/Archive SAST, `assert` en Producción y SCA (`v0.2.0`)
- **Given** un proyecto con `sql = f"SELECT * FROM t WHERE id={uid}"` seguido de `cursor.execute(sql)`, una llamada a `ET.fromstring(raw)`, `tar.extractall(dest)`, un `assert user.is_admin` en código productivo y `requests==2.31.0` en `requirements.txt`.
- **When** el usuario ejecuta `qeval scan .`.
- **Then** `SEC-002` reporta el SQLi por taint tracking (`CRITICAL`), XML inseguro (`MEDIUM`) y `extractall` sin `filter` (`HIGH`); `SEC-004` reporta el `assert` en producción (`LOW`); y `SEC-005` reporta `requests==2.31.0` como dependencia vulnerable (`HIGH`).

### Escenario 8: Código Muerto (`MAINT-005`), Clones Tipo 2 y Funciones Anidadas (`v0.2.0`)
- **Given** una función privada `_legacy_helper()` nunca referenciada, dos funciones con la misma estructura algorítmica pero variables renombradas (clon Tipo 2 $\ge 10$ líneas) y una factoría `crear_app()` con una ruta anidada compleja (`CC > 5`, `sloc >= 10`).
- **When** el usuario ejecuta `qeval scan .`.
- **Then** se emiten hallazgos `MAINT-005` sobre `_legacy_helper`, `MAINT-003` sobre el clon Tipo 2, y el parser desglosa `crear_app.<nested>` además de `crear_app`.

### Escenario 9: Cohesión $LCOM4$ (`COMP-003`), Fronteras de Capas (`ARCH-003`) y Rust (`v0.2.0`)
- **Given** una clase Python con 6 métodos repartidos en 2 grupos disjuntos de atributos `self.*` ($LCOM4 = 2$), un módulo `domain/order.py` que importa `api/routes.py`, y un módulo Rust con un `trait Storage` con 1 única implementación `impl Storage for DiskStorage` y un ciclo `use crate::b` / `use crate::a`.
- **When** el usuario ejecuta `qeval scan .`.
- **Then** se reporta `COMP-003` ($LCOM4 = 2$), `ARCH-003` sobre la violación `domain -> api`, y `OVER-001` + `ARCH-002` sobre los módulos Rust.

### Escenario 10: Hotspot Coverage (`TEST-004`) y Test Smells Tautológicos (`TEST-003`) (`v0.2.0`)
- **Given** un archivo `engine.py` con una función `CC=14` y un `coverage.xml` donde `engine.py` tiene `25%` de cobertura de línea (aunque el proyecto global tenga `82%`), junto con un test que solo hace `assert True` y llama a `time.sleep(1)`.
- **When** el usuario ejecuta `qeval scan .`.
- **Then** `TEST-004` reporta el hotspot complejo insuficientemente cubierto (`HIGH`) y `TEST-003` reporta tanto la aserción tautológica / test sin aserciones efectivas como el uso de `time.sleep()`.

### Escenario 11: Pirámide de Testing (Unit, Integración, E2E y UAT/BDD) (`TEST-005`)
- **Given** un proyecto con tests E2E Playwright (incluyendo un test E2E sobre-mockeado con 2 decoradores `@patch`), tests de integración con FastAPI `TestClient`, un archivo Gherkin `.feature` (`Scenario:` con `Given`/`When`/`Then` y otro escenario sin `Then`), y menos de un `30%` de tests unitarios.
- **When** el usuario ejecuta `qeval scan .`.
- **Then** `qeval` clasifica los 4 niveles (`unit`, `integration`, `e2e`, `uat_bdd`), extrae los escenarios `.feature` evaluando sus pasos `Then` como aserciones (`TEST-003` si falta), publica métricas `TEST-005-UNIT`, `TEST-005-INT` y `TEST-005-E2E`, y emite hallazgos `TEST-005` por pirámide invertida y por E2E sobre-mockeado.

### Escenario 12: Modernización de Patrones/SDKs (`MAINT-006`) y Vulnerabilidades en Tiempo Real OSV.dev (`--live-vulns` / `SEC-005`)
- **Given** un proyecto Python con `from typing import List, Optional`, `datetime.utcnow()`, `import google.generativeai`, `@validator("x")`, `Model.parse_obj(data)`, `@app.on_event("startup")`, código JS con `var` y `JSON.parse(JSON.stringify(...))`, además de lockfiles `uv.lock` y `Cargo.lock` con paquetes vulnerables consultables vía OSV.dev.
- **When** el usuario ejecuta `qeval scan . --live-vulns`.
- **Then** `MAINT-006` reporta los patrones y SDKs deprecados (incluyendo `HIGH` por `google.generativeai`), `SEC-005` reporta los avisos `CVE`/`GHSA`/`RUSTSEC` devueltos por OSV.dev y una segunda ejecución dentro de las 24h reutiliza la caché local sin repetir la consulta remota.

### Escenario 13: Medición de Deuda Técnica SQALE (horas, TDR%) e Interés por Git Churn
- **Given** un repositorio Git con historial reciente de commits donde `hot.py` se ha modificado en múltiples commits y acumula deuda elevada (`COMP-001` / `MAINT-002` / `SEC-*`) mientras `cold.py` solo tiene 1 commit y poca deuda, además de otro repositorio sin `.git`.
- **When** el usuario ejecuta `qeval scan` sobre ambos proyectos.
- **Then** `report.summary.technical_debt` reporta el principal total en minutos, horas y días persona (`8h/día`), el `tdr_percent` y `sqale_rating` (`A`–`E`), prioriza `hot.py` por encima de `cold.py` en `hotspots` según `interest_score = debt_minutes * (1 + git_commits_180d)`, y en el proyecto sin `.git` degrada gracefully con `git_available = False` y `git_commits_180d = 0`.

### Escenario 14: Errores Típicos de Agentes (`AGENT-001` .. `AGENT-006`) (`v0.4.0`)
- **Given** un proyecto con `pyproject.toml` que declara `requests`, un módulo que importa un paquete inexistente (`fastjsonx`) y un símbolo local inexistente (`compute_tax`), usa una variable con errata (`coupn`), traga `except Exception: pass`, deja `raise NotImplementedError` en una función normal, un test que parchea `shop.service.total` y luego llama a `service.total`, y otro proyecto con un error de sintaxis.
- **When** el usuario ejecuta `qeval scan`.
- **Then** se reportan `AGENT-002` (sin marcar `requests`, que está declarado), `AGENT-003`, `AGENT-004`, `AGENT-005` y `AGENT-006`; el proyecto con error de sintaxis recibe `AGENT-001` `CRITICAL`; y en ambos casos el Quality Gate falla por *Hard Blocker* aunque el score global sea alto. Los imports dentro de `try/except ImportError` o `if TYPE_CHECKING` y los métodos de un `Protocol` no generan hallazgos.

### Escenario 15: Cobertura No Fiable y Supresiones Visibles (`TEST-006`) (`v0.4.0`)
- **Given** un `coverage.xml` con `line-rate="1.0"` pero sin datos por archivo, otro con datos por archivo pero más antiguo que el código, y un `eval()` silenciado con `# qeval:ignore SEC-002`.
- **When** el usuario ejecuta `qeval scan`.
- **Then** ambos reportes se descartan con `TEST-006` y el pilar de tests vuelve al modo estático (tope `75.0`); el resumen incluye `suppressed = {"total": 1, "inline": 1, "config": 0, "by_rule": {"SEC-002": 1}}` y la cabecera del terminal lo muestra.

**Código generado:** los archivos de código y tests cuya cabecera (comentarios de las 15 primeras líneas) dice que son generados (`@generated`, `DO NOT EDIT`, `DO NOT MODIFY`, `auto-generated`, `automatically generated`) no se analizan, porque nadie los escribe a mano; el informe los cuenta en `project.files_scanned.generated`. Se desactiva con `[scan] skip_generated = false`. En `qeval check`, marcar como generado un archivo que se analizaba en la base es `TAMPER-006` (`HIGH`), y añadir un archivo nuevo ya marcado, `TAMPER-006` (`MEDIUM`).

### Escenario 16: Verificación Diferencial y Anti-Manipulación (`qeval check`, `TAMPER-001` .. `TAMPER-005`) (`v0.4.0`)
- **Given** un repositorio git limpio y, sobre él, cambios sin commitear que borran un archivo de test, sustituyen una aserción por `assert True`, añaden `@pytest.mark.skip`, añaden `# noqa` y relajan `.qeval.toml`, más otro cambio que introduce un nombre no definido.
- **When** el usuario ejecuta `qeval check .` (base `HEAD`, `--fail-on high`).
- **Then** el árbol limpio pasa con código `0`; con los cambios, se reportan `TAMPER-001` a `TAMPER-005` y `AGENT-003` como hallazgo nuevo, el código de salida es `1`, ambas versiones se analizan con la configuración de la base, y `git status` no cambia (la base se exporta con `git archive`).

### Escenario 17: *Stop Hook* de Claude Code (`qeval check --hook`) (`v0.4.0`)
- **Given** un repositorio con una regresión y el hook `Stop` configurado con `qeval check --hook`.
- **When** Claude Code ejecuta el hook con `{"cwd": ..., "stop_hook_active": false}` y, tras el bloqueo, con `stop_hook_active: true`.
- **Then** la primera ejecución sale con código `2` y el informe en stderr (que se devuelve al agente); la segunda sale con `0` para no entrar en bucle; y si `cwd` no es un repositorio git sale con `0` sin bloquear.

### Escenario 18: Parser JS/TS Robusto (`v0.4.0`)
- **Given** código TypeScript con firmas multilínea, `async function`, arrow functions con tipo de retorno, métodos de clase, imports multilínea con `type`, una `interface` con métodos, `?.` y `??`, y texto con forma de función dentro de comentarios y strings.
- **When** se construye el contexto del proyecto.
- **Then** se extraen `load`, `shout` y `get` con sus parámetros, no se extraen las falsas funciones de comentarios o strings, `??` suma complejidad y `?.` no, el import resuelve a `src/types.ts`, la `interface` con métodos cuenta como abstracción (las de solo datos no) y `it.skip` se reconoce como test.

### Escenario 19: Cobertura de las Líneas Cambiadas (`TEST-007`, `TEST-008`) (`v0.4.0`)
- **Given** un repositorio git con `shop/pricing.py` probado, y un cambio sin commitear que añade `apply_coupon()` sin tests.
- **When** el usuario ejecuta `qeval check . --run-tests`.
- **Then** `qeval` ejecuta `pytest --cov --cov-report=xml`, cruza `git diff -U0` (y los archivos nuevos) con las líneas del reporte y emite `TEST-007` `HIGH` con el porcentaje (`< min_diff_coverage`, 80% por defecto) y los rangos sin cubrir por archivo (los archivos que el reporte no menciona cuentan como no cubiertos); al añadir un test que ejecuta `apply_coupon()` la cobertura del cambio llega al 100% y el check pasa; si un test falla se emite `TEST-008` con los tests `FAILED`; sin `--run-tests`, un reporte anterior a los cambios produce `TEST-007` `MEDIUM` (`HIGH` con `require_diff_coverage = true`) y la ausencia de reporte no bloquea salvo con esa opción. Formatos por línea soportados: Cobertura XML, LCOV, coverage.py JSON e Istanbul `coverage-final.json`.

---

## 7. Estructura de Proyecto y Plan de Implementación Modular

Una vez validada esta especificación, la implementación seguirá la metodología SDD construyendo cada módulo contra los contratos y criterios de aceptación aquí definidos.

### Estructura de Directorios Propuesta

```text
app_qualityevaluator/
├── SPEC.md
├── pyproject.toml
├── README.md
├── src/
│   └── qeval/
│       ├── __init__.py
│       ├── cli.py                  # Comandos Typer (scan, init, rules, explain)
│       ├── config.py               # Carga y validación de .qeval.toml + flags
│       ├── models.py               # Modelos Pydantic (EvaluationReport, Finding, etc.)
│       ├── scanner.py              # Descubrimiento de archivos, .gitignore, clasificación
│       ├── parsers/
│       │   ├── base.py             # Interfaz LanguageParser y ParsedModule
│       │   ├── python_parser.py    # Implementación AST nativa para Python
│       │   ├── jsts_parser.py      # Parser estructurado para JS/TS
│       │   └── generic_parser.py   # Fallback heurístico agnóstico
│       ├── evaluators/
│       │   ├── base.py             # Interfaz BaseEvaluator y catálogo de reglas
│       │   ├── maintainability.py  # MAINT-001 .. MAINT-004
│       │   ├── complexity.py       # COMP-*, ARCH-*, OVER-*, grafo y Tarjan SCC
│       │   ├── tests_coverage.py   # TEST-001 .. TEST-003 + parsers XML/LCOV/JSON
│       │   └── security.py         # SEC-001 .. SEC-004 + entropía Shannon
│       ├── ai/
│       │   └── semantic_analyzer.py # Integración opcional con google-genai
│       ├── scoring.py              # Normalización, pesos, grados y Quality Gate
│       └── reporters/
│           ├── terminal.py         # Renderizado visual con Rich
│           ├── json_reporter.py    # Exportación JSON
│           └── markdown_reporter.py # Exportación Markdown
└── tests/
    ├── fixtures/                   # Repositorios sintéticos (bueno, sobre-ingeniería, inseguro, TS)
    ├── test_scanner_parsers.py
    ├── test_maintainability.py
    ├── test_complexity_arch.py
    ├── test_overengineering.py
    ├── test_coverage_security.py
    ├── test_scoring_cli.py
    └── test_ai_analyzer.py         # Tests con mock del cliente Gemini
```

### Fases de Implementación (Post-Validación de Spec)

1. **Fase 2 — Cimientos, Modelos y Escáner:** Setup de `pyproject.toml` (con `uv` / `pytest`), modelos Pydantic (`models.py`), `config.py`, `scanner.py` y los tres parsers (`python_parser`, `jsts_parser`, `generic_parser`) con sus tests unitarios.
2. **Fase 3 — Evaluadores de Mantenibilidad, Complejidad y Arquitectura:** Implementación de `MaintainabilityEvaluator` (MI, God Files, DRY, tipado) y `ComplexityArchitectureEvaluator` (ciclomática, cognitiva, grafo de dependencias, Tarjan SCC, y detectores `OVER-001/002/003`).
3. **Fase 4 — Evaluadores de Tests y Seguridad:** Implementación de `TestCoverageEvaluator` (ingesta `coverage.xml`/`lcov.info`, `--run-tests`, ratio y test smells) y `SecurityEvaluator` (regex + entropía Shannon, SAST, criptografía, higiene).
4. **Fase 5 — Motor de Scoring, Reporters, CLI y Analizador IA:** Implementación de `scoring.py`, los tres reporters (`Terminal`, `JSON`, `Markdown`), la CLI completa en `cli.py` (`scan`, `init`, `rules`, `explain`) y `semantic_analyzer.py` para `--ai`.
5. **Fase 6 — Validación E2E contra Criterios de Aceptación:** Ejecución de la suite completa contra *fixtures* sintéticos que reproduzcan exactamente los Escenarios 1 al 6, además de auto-análisis ejecutando `qeval scan .` sobre el propio proyecto `app_qualityevaluator`.
