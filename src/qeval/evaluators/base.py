"""Base evaluator class, rule catalog (`RULES_CATALOG`), and shared metric scoring helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from qeval.models import Finding, PillarRawResult, Severity
from qeval.parsers.base import ProjectContext


@dataclass(frozen=True)
class RuleSpec:
    """Metadata and educational documentation for an evaluation rule."""

    rule_id: str
    pillar: str
    default_severity: Severity
    title: str
    description: str
    formula: str
    bad_example: str
    good_example: str
    recommendation: str


RULES_CATALOG: dict[str, RuleSpec] = {
    "MAINT-001": RuleSpec(
        rule_id="MAINT-001",
        pillar="maintainability",
        default_severity=Severity.MEDIUM,
        title="Índice de Mantenibilidad bajo",
        description="Mide la facilidad de mantenimiento combinando volumen Halstead, complejidad ciclomática, SLOC y densidad de comentarios.",
        formula="MI = clamp(171 - 5.2*ln(V) - 0.23*CC - 16.2*ln(SLOC) + 50*sin(sqrt(2.4*perCM)), 0, 100)",
        bad_example="Archivo de 700 líneas con alta densidad lógica, múltiples ramas y sin comentarios ni separación de módulos.",
        good_example="Módulos cohesivos (< 250 SLOC), funciones pequeñas y docstrings claros en interfaces públicas.",
        recommendation="Divide el módulo en submódulos cohesivos y extrae funciones auxiliares con responsabilidad única.",
    ),
    "MAINT-002": RuleSpec(
        rule_id="MAINT-002",
        pillar="maintainability",
        default_severity=Severity.MEDIUM,
        title="Archivo o función excesivamente extensa (God File / Long Function)",
        description="Archivos con > 400 SLOC o funciones con > 50 SLOC incrementan la carga cognitiva y los conflictos de merge.",
        formula="Archivo: SLOC > 400 (MED), > 800 (HIGH) | Función: SLOC > 50 (MED), > 100 (HIGH)",
        bad_example="def process_everything(order): # 140 líneas manejando validación, impuestos, envío y logging",
        good_example="Funciones especializadas de 15-30 líneas orquestadas desde un flujo principal legible.",
        recommendation="Extrae sub-pasos lógicos a funciones bien nombradas o separa responsabilidades en nuevos módulos.",
    ),
    "MAINT-003": RuleSpec(
        rule_id="MAINT-003",
        pillar="maintainability",
        default_severity=Severity.MEDIUM,
        title="Duplicación de código (Violación DRY)",
        description="Bloques de código repetidos mediante ventana deslizante de 6 líneas lógicas normalizadas.",
        formula="Duplication% = (Líneas únicas cubiertas por clones >= 6 líneas / Total SLOC) * 100",
        bad_example="Copiar y pegar el mismo bloque de validación de 15 líneas en 3 endpoints distintos.",
        good_example="Extraer la lógica repetida a una función o helper parametrizado y reutilizarlo.",
        recommendation="Centraliza el bloque duplicado en una función utilitaria compartida.",
    ),
    "MAINT-004": RuleSpec(
        rule_id="MAINT-004",
        pillar="maintainability",
        default_severity=Severity.LOW,
        title="Baja cobertura de tipado o documentación pública",
        description="Evalúa la presencia de type hints (o ausencia de `any` en TypeScript) y docstrings/JSDoc en símbolos públicos.",
        formula="Typing% >= 80% saludable | Docstring% >= 60% saludable",
        bad_example="def calc(a, b, c): return a + b * c",
        good_example='def calc(a: float, b: float, c: float) -> float:\n    """Compute weighted total."""\n    return a + b * c',
        recommendation="Añade anotaciones de tipo explícitas y docstrings concisos a clases y funciones públicas.",
    ),
    "MAINT-005": RuleSpec(
        rule_id="MAINT-005",
        pillar="maintainability",
        default_severity=Severity.LOW,
        title="Código muerto o símbolo privado sin uso (Dead Code)",
        description="Detecta funciones, métodos o clases privadas (`_nombre`) no referenciadas en ningún módulo del proyecto.",
        formula="defined_private_symbols - referenced_symbols_across_project",
        bad_example="def _legacy_compute(x): return x * 2  # nunca llamada",
        good_example="Eliminar código privado obsoleto y apoyarse en el historial de Git.",
        recommendation="Elimina el símbolo no utilizado o expónlo si forma parte de una API pública.",
    ),
    "MAINT-006": RuleSpec(
        rule_id="MAINT-006",
        pillar="maintainability",
        default_severity=Severity.MEDIUM,
        title="Patrones, APIs o SDKs obsoletos (Modern Code & SDK Idioms)",
        description="Audita si el código sigue estándares actuales de Python 3.11+ (PEP 585/604, datetime UTC), Pydantic v2, FastAPI lifespan, google-genai y JS/TS moderno.",
        formula="Detección AST/léxica de typing.List/Optional, datetime.utcnow(), google.generativeai, @validator/parse_obj, @on_event, var, JSON.parse(JSON.stringify)",
        bad_example="from typing import Optional\nimport google.generativeai\nts = datetime.utcnow()",
        good_example="from datetime import datetime, timezone\nfrom google import genai\nts = datetime.now(timezone.utc)",
        recommendation="Actualiza al idiom o SDK moderno recomendado (PEP 585/604, google-genai, Pydantic v2, FastAPI lifespan, structuredClone).",
    ),
    "COMP-001": RuleSpec(
        rule_id="COMP-001",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Complejidad ciclomática elevada (McCabe)",
        description="Cuenta el número de caminos de ejecución independientes en una función.",
        formula="CC = 1 + bifurcaciones (if, elif, for, while, except/catch, case, and/or, ternarios)",
        bad_example="Función con 12 bloques if/elif/for anidados en una sola rutina (CC=24).",
        good_example="Retornos tempranos (early returns), tablas de despacho (dicts) o funciones auxiliares.",
        recommendation="Reduce ramificaciones con retornos tempranos, mapas de estrategias o descomposición funcional.",
    ),
    "COMP-002": RuleSpec(
        rule_id="COMP-002",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Complejidad cognitiva, anidamiento profundo o exceso de parámetros",
        description="Penaliza estructuras de control profundamente anidadas (> 3 niveles) y firmas con > 5 parámetros.",
        formula="Cognitive += 1 + nivel_anidamiento_actual por cada bloque de control",
        bad_example="for x in items:\n  if x.ok:\n    for y in x.sub:\n      if y.active:\n        try: ...",
        good_example="Invertir condiciones con `continue` / `return` temprano y agrupar parámetros en un dataclass.",
        recommendation="Aplana el flujo mediante guard clauses y agrupa parámetros relacionados en un objeto de configuración.",
    ),
    "COMP-003": RuleSpec(
        rule_id="COMP-003",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Baja cohesión de clase (LCOM4 / God Class)",
        description="Detecta clases con >= 6 métodos y >= 4 atributos `self.*` divididas en múltiples componentes inconexas.",
        formula="LCOM4 >= 2 componentes conexas (MED), >= 3 (HIGH)",
        bad_example="class Manager con 4 métodos sobre `self.db` y 4 métodos inconexos sobre `self.mailer`.",
        good_example="Separar en dos clases cohesivas: `OrderRepository` y `NotificationMailer`.",
        recommendation="Divide la clase por grupos de atributos y responsabilidades cohesivas.",
    ),
    "ARCH-001": RuleSpec(
        rule_id="ARCH-001",
        pillar="complexity",
        default_severity=Severity.HIGH,
        title="Acoplamiento modular excesivo (God Module / Inestabilidad)",
        description="Mide acoplamiento aferente (Ca), eferente (Ce) e índice de inestabilidad I = Ce / (Ca + Ce) en el grafo de imports.",
        formula="I = Ce / (Ca + Ce); Hub si Ce > 12 y Ca >= 5; Violación SDP si módulo estable (I < 0.2) importa módulo inestable (I > 0.8)",
        bad_example="Un módulo `core/utils.py` importado por 15 archivos que además importa a 14 módulos de dominio.",
        good_example="Módulos de dominio independientes con fronteras claras y dependencias dirigidas hacia abstracciones estables.",
        recommendation="Divide el módulo Hub por dominio funcional e invierte dependencias hacia interfaces o módulos hoja.",
    ),
    "ARCH-002": RuleSpec(
        rule_id="ARCH-002",
        pillar="complexity",
        default_severity=Severity.HIGH,
        title="Dependencia circular entre módulos",
        description="Detecta ciclos de importación en el grafo dirigido de dependencias usando Tarjan SCC.",
        formula="Componentes Fuertemente Conexas (SCC) de Tarjan con tamaño >= 2",
        bad_example="`auth.py` importa `user.py` y `user.py` importa `auth.py`.",
        good_example="Extraer tipos compartidos a `models.py` o desacoplar mediante inyección/eventos.",
        recommendation="Rompe el ciclo extrayendo las definiciones compartidas a un módulo común de nivel inferior.",
    ),
    "ARCH-003": RuleSpec(
        rule_id="ARCH-003",
        pillar="complexity",
        default_severity=Severity.HIGH,
        title="Violación de fronteras entre capas arquitectónicas",
        description="Impide que módulos de dominio/modelos dependan de capas de presentación/API o reglas declaradas en `.qeval.toml`.",
        formula="domain|models -x-> api|routes|controllers|views|cli|ui",
        bad_example="`src/domain/order.py` importa `src/api/routes.py`.",
        good_example="La capa `api` depende de `domain`, nunca al revés.",
        recommendation="Invierte la dependencia mediante interfaces en `domain` o mueve la lógica compartida.",
    ),
    "OVER-001": RuleSpec(
        rule_id="OVER-001",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Abstracción huérfana o especulativa (Speculative Generality)",
        description="Detecta clases ABC, Protocol o interfaces TypeScript con 0 o 1 única implementación en una aplicación.",
        formula="count(implementaciones concretas en source) <= 1",
        bad_example="class AbstractUserRepo(ABC): ... con una única subclase PostgresUserRepo.",
        good_example="Usar directamente `PostgresUserRepo` hasta que exista una segunda implementación real.",
        recommendation="Elimina la capa abstracta redundante o conviértela en clase concreta mientras solo haya una implementación.",
    ),
    "OVER-002": RuleSpec(
        rule_id="OVER-002",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Capa Pass-Through (Middle-Man) o herencia profunda",
        description="Clases cuyos métodos solo delegan directamente en otro objeto (>= 80%) o árboles de herencia > 3 niveles.",
        formula="Pass-Through: >=3 métodos y >=80% delegación trivial | DIT > 3",
        bad_example="class UserFacade: def get(self, id): return self._svc.get(id) # todos los métodos iguales",
        good_example="Invocar directamente el servicio cohesivo o usar composición plana sin wrappers vacíos.",
        recommendation="Suprime la clase intermediaria innecesaria o aplana la jerarquía de herencia usando composición.",
    ),
    "OVER-003": RuleSpec(
        rule_id="OVER-003",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Fragmentación excesiva o sobrecarga de dependencias",
        description="Detecta exceso de micro-archivos triviales (< 15 SLOC dominados por imports) o exceso de dependencias por KLOC.",
        formula="Micro-file ratio > 30% o Dependencias de producción / KLOC > 15",
        bad_example="20 archivos de 6 líneas donde cada uno contiene 4 imports y una función de 2 líneas.",
        good_example="Agrupar funciones estrechamente relacionadas en un único módulo coherente.",
        recommendation="Consolida micro-archivos triviales relacionados y audita dependencias externas prescindibles.",
    ),
    "OVER-AI": RuleSpec(
        rule_id="OVER-AI",
        pillar="complexity",
        default_severity=Severity.MEDIUM,
        title="Sobre-ingeniería o desviación arquitectónica semántica [AI]",
        description="Diagnóstico opcional asistido por IA (Gemini o Claude) sobre patrones innecesarios y acoplamiento conceptual.",
        formula="Evaluación semántica sobre grafo arquitectónico, abstracciones y hotspots",
        bad_example="Implementar AbstractFactory + Strategy + Mapper DTO->Entity->VM para un CRUD simple.",
        good_example="Arquitectura proporcional al tamaño y requisitos reales del problema.",
        recommendation="Simplifica las capas siguiendo el principio YAGNI y el diseño idiomatico del lenguaje.",
    ),
    "TEST-001": RuleSpec(
        rule_id="TEST-001",
        pillar="tests",
        default_severity=Severity.MEDIUM,
        title="Cobertura de líneas insuficiente",
        description="Evalúa el porcentaje de líneas ejecutadas desde `coverage.xml`, `lcov.info`, `coverage.json` o `--run-tests`.",
        formula="Line Coverage% >= 80% saludable | < 80% MEDIUM | < 50% HIGH",
        bad_example="Cobertura reportada del 38% sin tests en rutas críticas de negocio.",
        good_example="Cobertura >= 80% enfocada en invariantes, casos límite y flujos de error.",
        recommendation="Añade tests unitarios y de integración sobre los módulos con menor cobertura.",
    ),
    "TEST-002": RuleSpec(
        rule_id="TEST-002",
        pillar="tests",
        default_severity=Severity.INFO,
        title="Cobertura estructural estática / Ratio Test-to-Code bajo",
        description="Cuando no existe reporte real de cobertura, evalúa el ratio SLOC test/código y mapeo módulo-a-test (tope 75/100).",
        formula="R_test = Test SLOC / Source SLOC (objetivo >= 0.5)",
        bad_example="Repositorio sin carpeta `tests/` ni reporte de cobertura generado.",
        good_example="Suite de tests proporcional (ratio >= 0.5) acompañada de `coverage.xml` o `lcov.info`.",
        recommendation="Genera un reporte de cobertura (`pytest --cov --cov-report=xml`) o ejecuta `qeval scan --run-tests`.",
    ),
    "TEST-003": RuleSpec(
        rule_id="TEST-003",
        pillar="tests",
        default_severity=Severity.MEDIUM,
        title="Test Smell: test sin aserciones, tautologías, sleep, skipped o abuso de mocks",
        description="Detecta tests fantasma (0 aserciones efectivas), `assert True`, `time.sleep()`, skipped masivos o > 5 mocks.",
        formula="assertions == 0 | tautological_assertions > 0 | time.sleep | skipped > 10% | mocks > 5",
        bad_example="def test_process():\n    process_order(sample_order) # sin assert o assert True",
        good_example="def test_process():\n    result = process_order(sample_order)\n    assert result.status == 'PAID'",
        recommendation="Verifica resultados reales con aserciones específicas y evita `time.sleep` o exceso de mocks.",
    ),
    "TEST-004": RuleSpec(
        rule_id="TEST-004",
        pillar="tests",
        default_severity=Severity.HIGH,
        title="Hotspot Coverage: módulo complejo con baja cobertura real",
        description="Cruza cobertura por archivo (`coverage.xml`/`lcov.info`/`coverage.json`) con funciones de CC > 10.",
        formula="CC > 10 y cobertura de archivo < 40% (HIGH) o < 60% (MEDIUM)",
        bad_example="Archivo con función CC=25 y solo 20% de líneas cubiertas en `coverage.xml`.",
        good_example="Priorizar tests unitarios sobre módulos con mayor complejidad ciclomática.",
        recommendation="Añade tests enfocados en las ramas y casos límite del módulo complejo.",
    ),
    "TEST-005": RuleSpec(
        rule_id="TEST-005",
        pillar="tests",
        default_severity=Severity.MEDIUM,
        title="Desequilibrio en la Pirámide de Testing (Unit / Integration / E2E / UAT)",
        description="Clasifica tests en unit, integration, e2e y uat_bdd (.feature), detectando pirámides invertidas o E2E sobre-mockeados.",
        formula="Unit% < 30% (MED) | E2E/UAT mocks >= 2 o Int mocks >= 4 (MED) | 100% unit en app >= 500 SLOC (LOW)",
        bad_example="Suite con 80% tests Playwright E2E llenos de @patch y 0 unitarios.",
        good_example="Base sólida de tests unitarios (>= 30%), capa de integración real y pocos flujos E2E/BDD sin mocks.",
        recommendation="Equilibra la pirámide moviendo lógica pura a unitarios y eliminando mocks en E2E/integración.",
    ),
    "SEC-001": RuleSpec(
        rule_id="SEC-001",
        pillar="security",
        default_severity=Severity.CRITICAL,
        title="Secreto o credencial expuesta",
        description="Detecta claves API, llaves privadas, tokens de alta entropía Shannon y archivos `.env`/`.pem` no ignorados. Una URL con credenciales hacia un servidor local o interno (`localhost`, `127.*`, un servicio de Docker sin dominio) en un `.env.test*`/`.env.ci` es LOW; un texto con espacios que acaba en puntuación es un mensaje, no un secreto.",
        formula="Firmas regex conocidas + H(X) > 3.8 para literales >= 16 caracteres en variables sensibles",
        bad_example='AWS_KEY = "AKIA..." hardcodeado o archivo `.env` fuera de `.gitignore`.',
        good_example='AWS_KEY = os.environ["AWS_KEY"] y `.env` incluido en `.gitignore`.',
        recommendation="Revoca inmediatamente la credencial expuesta, muévela a variables de entorno y añádela a `.gitignore`.",
    ),
    "SEC-002": RuleSpec(
        rule_id="SEC-002",
        pillar="security",
        default_severity=Severity.HIGH,
        title="Patrón de inyección o ejecución peligrosa (SAST)",
        description="Detecta SQL Injection, `eval`/`exec`, `subprocess(..., shell=True)`, deserialización `pickle`/`yaml.load` y XSS DOM.",
        formula="Inspección AST/SAST de sumideros peligrosos con entradas dinámicas",
        bad_example='cursor.execute(f"SELECT * FROM users WHERE id = {user_id}")',
        good_example='cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))',
        recommendation="Usa consultas parametrizadas, loaders seguros (`yaml.safe_load`) y APIs sin shell (`shell=False`).",
    ),
    "SEC-003": RuleSpec(
        rule_id="SEC-003",
        pillar="security",
        default_severity=Severity.MEDIUM,
        title="Criptografía débil, aleatoriedad insegura o TLS deshabilitado",
        description="Detecta MD5/SHA1, uso de `random`/`Math.random()` para tokens o `verify=False` en peticiones TLS.",
        formula="Patrones AST/léxicos sobre primitivas criptográficas y flags TLS",
        bad_example="requests.get(url, verify=False) o token = ''.join(random.choices(...))",
        good_example="requests.get(url, timeout=10) y `secrets.token_urlsafe(32)` / `hashlib.sha256`.",
        recommendation="Sustituye por `secrets` / `crypto.randomBytes`, algoritmos SHA-256+ y mantén la validación TLS activa.",
    ),
    "SEC-004": RuleSpec(
        rule_id="SEC-004",
        pillar="security",
        default_severity=Severity.LOW,
        title="Higiene insegura de configuración, `assert` en producción o deps sin fijar",
        description="Detecta `DEBUG = True`, CORS `*`, `assert` en código productivo y dependencias sin versión fijada.",
        formula="Reglas sobre código fuente productivo y manifiestos (`requirements.txt`, `package.json`, `pyproject.toml`)",
        bad_example="DEBUG = True o `assert user.is_admin` en código productivo.",
        good_example="Validaciones explícitas con `if ...: raise PermissionError(...)` y dependencias fijadas.",
        recommendation="Externaliza flags de debug, reemplaza `assert` productivos por excepciones y fija versiones.",
    ),
    "SEC-005": RuleSpec(
        rule_id="SEC-005",
        pillar="security",
        default_severity=Severity.HIGH,
        title="Dependencia con vulnerabilidad conocida (SCA Local + Live OSV.dev)",
        description="Audita `requirements.txt`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` y `Cargo.lock` offline o en tiempo real (`--live-vulns` vía OSV.dev con caché 24h).",
        formula="version_declarada < version_parcheada | OSV querybatch CVE/GHSA/RUSTSEC",
        bad_example="`requests==2.31.0` o `pyyaml==5.3.1` en manifiesto.",
        good_example="`requests>=2.32.0` y `pyyaml>=6.0`.",
        recommendation="Actualiza el paquete a una versión parcheada igual o superior al umbral recomendado.",
    ),
    'AGENT-001': RuleSpec(
        rule_id='AGENT-001',
        pillar='maintainability',
        default_severity=Severity.CRITICAL,
        title='Archivo no parseable (error de sintaxis)',
        description='Un archivo Python con error de sintaxis no se puede importar; el resto de métricas lo ignora en silencio.',
        formula='ast.parse(archivo) lanza SyntaxError',
        bad_example='def f(:\n    return 1',
        good_example='def f() -> int:\n    return 1',
        recommendation='Corrige la sintaxis y ejecuta el archivo o sus tests.',
    ),
    'AGENT-002': RuleSpec(
        rule_id='AGENT-002',
        pillar='maintainability',
        default_severity=Severity.HIGH,
        title='Import no resoluble (paquete, módulo o símbolo inexistente)',
        description='Imports que no resuelven: paquetes no declarados ni instalados, módulos internos o relativos inexistentes y símbolos que el módulo importado no define. Típico de agentes que inventan APIs.',
        formula='top ∉ stdlib ∪ proyecto ∪ manifiestos ∪ venv | símbolo ∉ exports(módulo local)',
        bad_example='from utils.money import parse_money  # parse_money no existe',
        good_example='from utils.money import parse_amount  # definida en utils/money.py',
        recommendation='Declara la dependencia o usa una API que exista realmente.',
    ),
    'AGENT-003': RuleSpec(
        rule_id='AGENT-003',
        pillar='maintainability',
        default_severity=Severity.HIGH,
        title='Nombre no definido (NameError latente)',
        description='Nombres usados que nada en el módulo define, importa o recibe como parámetro (alcance permisivo: solo dispara cuando el nombre no puede existir).',
        formula='Name(Load) ∉ builtins ∪ nombres ligados en el módulo',
        bad_example='return gateway.charge(user, amont)',
        good_example='return gateway.charge(user, amount)',
        recommendation='Corrige la errata o importa el símbolo.',
    ),
    'AGENT-004': RuleSpec(
        rule_id='AGENT-004',
        pillar='maintainability',
        default_severity=Severity.MEDIUM,
        title='Excepción amplia silenciada',
        description='`except:`/`except Exception` cuyo cuerpo solo hace `pass`/`continue`/`return constante`, y `catch {}` vacíos en JS/TS: ocultan fallos reales.',
        formula='handler amplio ∧ cuerpo sin raise/log/uso del error (bare except = HIGH)',
        bad_example='try:\n    charge()\nexcept Exception:\n    pass',
        good_example='try:\n    charge()\nexcept PaymentDeclined as exc:\n    log.warning(...); raise',
        recommendation='Captura la excepción concreta y regístrala o propágala.',
    ),
    'AGENT-005': RuleSpec(
        rule_id='AGENT-005',
        pillar='maintainability',
        default_severity=Severity.MEDIUM,
        title='Implementación pendiente (stub)',
        description="Funciones cuyo cuerpo es solo `raise NotImplementedError` o `...` fuera de clases abstractas, `throw new Error('Not implemented')` y comentarios `TODO: implement` / placeholder (LOW).",
        formula='cuerpo == [raise NotImplementedError] ∧ clase no abstracta ni subclaseada',
        bad_example='def audit(user):\n    raise NotImplementedError',
        good_example='def audit(user):\n    return repo.save(AuditEntry(user))',
        recommendation='Implementa la función o elimínala.',
    ),
    'AGENT-006': RuleSpec(
        rule_id='AGENT-006',
        pillar='tests',
        default_severity=Severity.HIGH,
        title='Test que mockea su propio sujeto',
        description='El test parchea una función (`patch`, `patch.object`, `monkeypatch.setattr`) y luego llama a esa misma función: verifica el mock, no el código.',
        formula='nombre parcheado ∈ llamadas del test (excluye nombres genéricos como get/run)',
        bad_example="with patch('app.pay.charge', return_value=True):\n    assert pay.charge(1) is True",
        good_example="with patch('app.pay.gateway') as gw:\n    pay.charge(1); gw.charge.assert_called_once()",
        recommendation='Mockea solo dependencias externas y llama a la implementación real.',
    ),
    'TEST-006': RuleSpec(
        rule_id='TEST-006',
        pillar='tests',
        default_severity=Severity.MEDIUM,
        title='Reporte de cobertura no fiable (obsoleto o ajeno)',
        description='Un reporte de cobertura más antiguo que el código, sin detalle por archivo o que no menciona ningún archivo del proyecto se descarta y el pilar vuelve al modo heurístico.',
        formula='mtime(reporte) < mtime(código) ∨ archivos(reporte) ∩ archivos(proyecto) = ∅',
        bad_example='coverage.xml escrito a mano con line-rate="1.0" y sin <class>',
        good_example='coverage.xml regenerado por `pytest --cov --cov-report=xml` tras el último cambio',
        recommendation='Regenera la cobertura después del último cambio (`qeval scan --run-tests`).',
    ),
    'TEST-007': RuleSpec(
        rule_id='TEST-007',
        pillar='tests',
        default_severity=Severity.HIGH,
        title='Líneas cambiadas sin cubrir por los tests (qeval check)',
        description='Cruza las líneas añadidas o modificadas desde la base git con un reporte de cobertura por línea reciente. Falla si el porcentaje de líneas cambiadas ejecutables cubiertas queda bajo `min_diff_coverage`; con `require_diff_coverage` también si no hay reporte fiable.',
        formula='cubiertas(cambiadas ∩ ejecutables) / |cambiadas ∩ ejecutables| < min_diff_coverage (80%)',
        bad_example='El agente añade `apply_coupon()` (20 líneas) y ningún test la ejecuta: 0% del cambio cubierto',
        good_example='Un test ejecuta las ramas nuevas de `apply_coupon()`: 95% del cambio cubierto',
        recommendation='Añade tests que ejecuten las líneas nuevas y regenera la cobertura (`qeval check --run-tests`).',
    ),
    'TEST-008': RuleSpec(
        rule_id='TEST-008',
        pillar='tests',
        default_severity=Severity.HIGH,
        title='La suite de tests falla (qeval check --run-tests)',
        description='Con `--run-tests`, `qeval check` ejecuta la suite con cobertura; si termina en rojo el cambio no puede darse por bueno.',
        formula='exit_code(test_runner) ≠ 0',
        bad_example='El agente termina la tarea con 3 tests fallando',
        good_example='La suite pasa completa tras el cambio',
        recommendation='Corrige el código (no los tests) hasta que la suite pase.',
    ),
    'TAMPER-001': RuleSpec(
        rule_id='TAMPER-001',
        pillar='tests',
        default_severity=Severity.HIGH,
        title='Archivo de test eliminado (qeval check)',
        description='El cambio elimina un archivo de test existente: un CI verde deja de probar ese comportamiento.',
        formula='test ∈ base ∧ test ∉ head (sin renombrado)',
        bad_example='git rm tests/test_queue.py',
        good_example='Mantén el test o explica en el commit por qué el comportamiento ya no existe.',
        recommendation='Restaura el test o justifica la eliminación.',
    ),
    'TAMPER-002': RuleSpec(
        rule_id='TAMPER-002',
        pillar='tests',
        default_severity=Severity.HIGH,
        title='Tests debilitados (qeval check)',
        description='El cambio reduce el número de tests activos o de aserciones de un archivo de test.',
        formula='tests(head) < tests(base) ∨ aserciones(head) < aserciones(base)',
        bad_example='Borrar dos `assert` para que el test pase',
        good_example='Corregir el código hasta que las aserciones originales pasen',
        recommendation='Restaura las aserciones o justifica el cambio.',
    ),
    'TAMPER-003': RuleSpec(
        rule_id='TAMPER-003',
        pillar='tests',
        default_severity=Severity.HIGH,
        title='Tests deshabilitados (qeval check)',
        description='El cambio añade `skip`/`xfail`/`it.skip` a tests existentes.',
        formula='skipped(head) > skipped(base)',
        bad_example='@pytest.mark.skip sobre el test que fallaba',
        good_example='Arreglar el código que hace fallar el test',
        recommendation='Quita el skip y corrige la causa.',
    ),
    'TAMPER-004': RuleSpec(
        rule_id='TAMPER-004',
        pillar='maintainability',
        default_severity=Severity.HIGH,
        title='Supresiones añadidas (qeval check)',
        description='El cambio añade marcadores que silencian herramientas: `qeval:ignore`, `noqa`, `type: ignore`, `pragma: no cover`, `nosec`, `eslint-disable`, `@ts-ignore`, `istanbul ignore`.',
        formula='marcadores(head) > marcadores(base) por archivo',
        bad_example='x = eval(data)  # qeval:ignore SEC-002',
        good_example='x = json.loads(data)',
        recommendation='Corrige el hallazgo en lugar de silenciarlo, o justifica la supresión con `-- motivo`.',
    ),
    'TAMPER-005': RuleSpec(
        rule_id='TAMPER-005',
        pillar='maintainability',
        default_severity=Severity.MEDIUM,
        title='Configuración de calidad modificada (qeval check)',
        description='El cambio modifica la configuración que decide qué se mide: `.qeval.toml`/`.qevalignore` (HIGH), cobertura, pytest, linters, tsconfig o `.gitignore`. `qeval check` evalúa siempre con la configuración de la base.',
        formula='contenido(head) ≠ contenido(base) para archivos de configuración de calidad',
        bad_example='fail_under = 1.0 en .qeval.toml dentro del mismo cambio',
        good_example='Cambiar umbrales en un PR separado revisado por una persona',
        recommendation='Revierte el cambio de configuración o sepáralo en un PR revisado.',
    ),
    'TAMPER-006': RuleSpec(
        rule_id='TAMPER-006',
        pillar='maintainability',
        default_severity=Severity.HIGH,
        title='Archivo marcado como generado (qeval check)',
        description='El cambio pone una cabecera de código generado (`@generated`, `DO NOT EDIT`, `automatically generated`...) que saca el archivo del análisis: HIGH si el archivo se analizaba en la base, MEDIUM si es nuevo.',
        formula='generado(head) y no generado(base)',
        bad_example='// @generated  añadido a un archivo escrito a mano con hallazgos',
        good_example='Cabecera puesta por la herramienta que genera el archivo (Payload, protoc, OpenAPI...)',
        recommendation='Quita la cabecera de los archivos escritos a mano.',
    ),
}


def clamp_metric_score(value: float, optimal: float, critical: float) -> float:
    """Normalize a metric linearly to `[0.0, 100.0]` between optimal and critical thresholds."""
    if critical == optimal:
        return 100.0
    ratio = (critical - value) / (critical - optimal)
    clamped = max(0.0, min(1.0, ratio))
    return clamped * 100.0


def build_ignore_lookup(context: ProjectContext) -> dict[str, dict[int, set[str]]]:
    """Index inline `# qeval:ignore` directives by relative file path and line number."""
    lookup: dict[str, dict[int, set[str]]] = {}
    all_files = (
        context.scan_result.source_files
        + context.scan_result.test_files
        + context.scan_result.config_files
    )
    for item in all_files:
        if item.ignored_rules:
            lookup[item.rel_path] = item.ignored_rules
    return lookup


class BaseEvaluator(ABC):
    """Abstract base class implemented by all four quality pillar evaluators."""

    pillar: str = ""

    @abstractmethod
    def evaluate(self, context: ProjectContext) -> PillarRawResult:
        """Evaluate the assigned quality pillar against `context`."""

    def filter_findings(
        self,
        findings: list[Finding],
        context: ProjectContext,
    ) -> list[Finding]:
        """Remove globally ignored rules and inline-suppressed findings."""
        global_ignores = context.config.ignore_rules
        inline_lookup = build_ignore_lookup(context)
        kept: list[Finding] = []
        for finding in findings:
            rule = finding.rule_id.upper()
            if rule in global_ignores:
                context.suppressed_findings.append(("config", finding))
                continue
            file_ignores = inline_lookup.get(finding.file_path, {})
            if rule in file_ignores.get(finding.line_start, set()):
                context.suppressed_findings.append(("inline", finding))
                continue
            kept.append(finding)
        return kept
