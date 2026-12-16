# Propuesta: un modelo de puntuación basado en perfiles de riesgo

[← Volver al README](../README.md)

> **Estado:** borrador para revisión (16 de diciembre de 2026). No hay nada planificado ni implementado. Este documento plantea qué debería medir qeval y cómo; las decisiones abiertas están al final.

## 1. Por qué replantearlo

Al analizar `fhwpc-platform` (un monorepo de unas 116.000 líneas de código en TypeScript y Python), la nota de **Mantenibilidad se quedó en 30 y no se movía** aunque se quitaran cientos de falsos positivos. La causa no está en las reglas, sino en la fórmula:

$$P_{findings} = \min\left(100,\; w_{crit} \cdot N_{CRITICAL} + \frac{10 \cdot N_{HIGH} + 4 \cdot N_{MEDIUM} + 1 \cdot N_{LOW}}{KLOC^{0.7}}\right)$$

- **Castiga el tamaño.** Al dividir entre $KLOC^{0.7}$ y no entre $KLOC$, con la misma proporción de problemas por línea un repo grande saca peor nota. En `fhwpc-platform` la penalización calculada es de unos **239**; con una división proporcional sería de unos **57**. Un proyecto de 1.000 líneas con la misma densidad de hallazgos tendría 57. Es decir, `fhwpc-platform` necesitaría **cuatro veces menos hallazgos por línea** para empatar.
- **Se satura.** El tope de 100 hace que, pasado un punto, la nota deje de reaccionar: quitar 400 hallazgos falsos no cambió ni una décima.
- **Cuenta hallazgos, no código afectado.** Una función de 51 líneas y otra de 99 pesan lo mismo; diez funciones largas en el mismo archivo pesan diez veces.
- **Los umbrales son elegidos a mano** (por ejemplo, CC media "óptima" 2,5 y "crítica" 15), no calibrados con datos de proyectos reales.

Antes de cambiar la fórmula, conviene fijar **qué** queremos medir.

## 2. Qué son la mantenibilidad y la complejidad

### Mantenibilidad

El vocabulario ISO/IEC/IEEE 24765 (heredero del glosario IEEE 610.12) la define como *la facilidad con la que un sistema o componente de software puede modificarse para cambiar o añadir funciones, corregir fallos, mejorar su rendimiento o adaptarse a un entorno distinto.* La ISO/IEC 25010 la divide en cinco subcaracterísticas:

| Subcaracterística | Pregunta que responde |
| :--- | :--- |
| **Modularidad** | ¿Un cambio en un componente afecta poco a los demás? |
| **Reusabilidad** | ¿Se pueden usar partes del sistema en otro contexto? |
| **Analizabilidad** | ¿Cuánto cuesta entender el código, localizar un fallo o prever el impacto de un cambio? |
| **Modificabilidad** | ¿Se puede cambiar sin introducir defectos ni degradar la calidad? |
| **Testabilidad** | ¿Cuánto cuesta definir y ejecutar pruebas que comprueben un cambio? |

La mantenibilidad es una propiedad **externa**: lo que de verdad se mide es el esfuerzo de cambiar el código (horas, defectos introducidos). **Ninguna métrica del código la mide directamente**: las métricas son indicadores indirectos que se correlacionan con ese esfuerzo.

Hay dos modelos de referencia:

- **Índice de Mantenibilidad (MI)** (Oman y Hagemeister, 1992; Coleman et al., 1994): una fórmula de regresión del tipo $171 - 5{,}2 \ln(V_{Halstead}) - 0{,}23\, CC - 16{,}2 \ln(LOC)$. Es la que usa hoy qeval (`MAINT-001`). Tiene críticas conocidas: es opaco (una nota baja no dice qué arreglar), lo domina el tamaño del archivo y, al promediarse, oculta los problemas concentrados.
- **Modelo SIG** (Heitlager, Kuipers y Visser, 2007). Es la base de las certificaciones ISO 25010 de TÜViT y se recalibra cada año. Mide propiedades concretas del código y relaciona cada una con las subcaracterísticas ISO: volumen, duplicación, tamaño de unidades, complejidad de unidades, interfaces de unidades, acoplamiento entre módulos, equilibrio de componentes e independencia de componentes.

### Complejidad

En informática "complejidad" tiene dos sentidos:

1. **Computacional**: el coste de un algoritmo ($O(n^2)$…). No es lo que mide qeval.
2. **Estructural o cognitiva del código**, en dos niveles:
   - **De unidad (función o método):**
     - *Complejidad ciclomática* (McCabe, 1976): número de caminos independientes; es el mínimo de casos de prueba para cubrirlos.
     - *Métricas de Halstead* (1977): volumen y dificultad, a partir de operadores y operandos.
     - *Complejidad cognitiva* (Campbell, SonarSource, 2018): cuánto cuesta **entender** el flujo; penaliza el anidamiento, que la ciclomática no distingue.
   - **De diseño (módulos y paquetes):**
     - *Acoplamiento y cohesión* (Stevens, Myers y Constantine, 1974).
     - *Métricas CK* para orientación a objetos (Chidamber y Kemerer, 1994): WMC, DIT, NOC, CBO, RFC y LCOM.
     - *Métricas de paquetes de Robert Martin*: acoplamiento aferente y eferente, inestabilidad y abstracción.
     - *Ciclos de dependencias.*

Brooks (1986) distingue la complejidad **esencial** (la del problema) de la **accidental** (la que se añade al resolverlo). Solo la segunda se puede reducir, pero las métricas miden las dos juntas: una nota baja en un dominio difícil (como los cálculos de carbono de `fhwpc-platform`) no siempre es un defecto.

### Cómo se relacionan

En la ISO 25010 **la complejidad no es una característica de calidad: es una causa.** Es un atributo interno que empeora la analizabilidad, la modificabilidad y la testabilidad. La complejidad es una de las **entradas** de la mantenibilidad, no algo paralelo a ella.

## 3. Problemas del modelo actual de qeval

1. **Doble conteo.** El pilar de Mantenibilidad usa el MI, que ya incluye la complejidad ciclomática, y el pilar de Complejidad la vuelve a medir. Las funciones largas penalizan en Mantenibilidad (`MAINT-002`) y, como suelen ser complejas, también en Complejidad.
2. **El tamaño se cuela en la nota.** El Emam et al. (2001) mostraron que muchas métricas de código predicen defectos **solo porque se correlacionan con el tamaño**. Si no se normaliza bien por tamaño, se acaba midiendo el tamaño y no la calidad. La fórmula actual (sección 1) cae en eso.
3. **Saturación** por el tope de 100 en la penalización.
4. **Umbrales sin calibrar**: no sabemos qué significa una "C" respecto a otros proyectos.
5. **Pilares que no corresponden a la ISO**: "Mantenibilidad" y "Complejidad y arquitectura" mezclan subcaracterísticas.

## 4. Propuesta

### 4.1. Perfiles de riesgo en lugar de contar hallazgos

Es el enfoque del modelo SIG. Para cada propiedad se mide **qué porcentaje de las líneas de código está en cada franja de riesgo**. Ejemplo ilustrativo para la complejidad ciclomática por función:

| Riesgo | CC por función | % de líneas de código del proyecto |
| :--- | :---: | :---: |
| Bajo | 1–10 | 80% |
| Moderado | 11–20 | 12% |
| Alto | 21–50 | 6% |
| Muy alto | > 50 | 2% |

(Las franjas 1–10 / 11–20 / 21–50 / >50 son las del artículo original de 2007; SIG las recalibró después con datos. Véase 4.2.)

La nota de la propiedad sale de ese perfil. Por ejemplo: "para un 4, como máximo un 20% del código en riesgo moderado o superior, un 5% en alto y un 0% en muy alto". Ventajas:

- **No depende del tamaño por construcción**: son porcentajes. Un repo de 100.000 líneas y uno de 1.000 con el mismo perfil sacan la misma nota.
- **Pondera por código afectado**: una función de 300 líneas en riesgo alto pesa más que una de 20.
- **No se satura**: cada mejora mueve el perfil.
- **Es explicable**: "el 8% de tu código está en funciones de riesgo alto; estas son las 10 que más pesan".

Los hallazgos (`MAINT-002`, `COMP-001`…) **se mantienen** como lista de cosas que corregir, pero dejan de mover la nota por cantidad.

Propiedades candidatas, con su perfil:

| Propiedad | Unidad | Qué se perfila | Subcaracterística ISO |
| :--- | :--- | :--- | :--- |
| Tamaño de unidades | función | líneas de la función | analizabilidad, testabilidad |
| Complejidad de unidades | función | complejidad ciclomática (¿o cognitiva?) | modificabilidad, testabilidad |
| Interfaces de unidades | función | número de parámetros | reusabilidad, analizabilidad |
| Duplicación | proyecto | % de líneas en bloques duplicados | analizabilidad, modificabilidad |
| Acoplamiento entre módulos | módulo | dependencias entrantes (*fan-in*) | modularidad, modificabilidad |
| Independencia de componentes | componente | % de código sin dependencias cruzadas entre componentes | modularidad, testabilidad |
| Volumen | proyecto | tamaño total (en años-persona estimados) | analizabilidad |

### 4.2. Umbrales calibrados con datos

Alves, Ypma y Visser (2010) propusieron derivar los umbrales de un **conjunto de referencia**: se analizan muchos proyectos, se ponderan las métricas por líneas de código y se fijan las franjas en percentiles (por ejemplo, 70, 80 y 90). Con ese método, SIG recalibró la complejidad ciclomática a franjas de **≤6, 7–8, 9–14 y >14** (calibración de 2011; los valores actuales de SIG no son públicos).

Para qeval supondría:

- Reunir un conjunto de referencia: por ejemplo, 50–100 repositorios abiertos por lenguaje (Python, TypeScript/JavaScript, Go, Rust), de tamaños y dominios variados.
- Calibrar las franjas de riesgo y las notas por percentiles de ese conjunto. SIG reparte sus estrellas así: 5% con 1 estrella, 30% con 2, 30% con 3, 30% con 4 y 5% con 5, de modo que 3 estrellas es la media del mercado.
- Publicar el conjunto y el script de calibración en el repo, para que sea reproducible.

Así una nota significa "mejor que el X% de proyectos comparables", y no "pasa un umbral que elegimos nosotros".

### 4.3. Pilares alineados con la ISO, sin solaparse

| Pilar propuesto | Propiedades | Sustituye a |
| :--- | :--- | :--- |
| **Unidades** | tamaño, complejidad e interfaces de unidades | parte de Mantenibilidad y de Complejidad |
| **Diseño** | acoplamiento, cohesión, ciclos, capas, independencia de componentes | resto de Complejidad y arquitectura |
| **Duplicación** | % de código duplicado | parte de Mantenibilidad |
| **Tests** | sin cambios en esta propuesta | Cobertura y tests |
| **Seguridad** | sin cambios en esta propuesta | Seguridad |

La **mantenibilidad** sería la **agregación** de Unidades, Diseño, Duplicación y Tests (según la correspondencia con la ISO de la tabla 4.1), no un pilar aparte. El MI saldría de la nota y quedaría como dato informativo.

Tipado, docstrings, código muerto y APIs obsoletas (`MAINT-004` a `MAINT-006`) no son propiedades de mantenibilidad en el modelo SIG. Habría que decidir si quedan como hallazgos sin peso en la nota o como una propiedad aparte (ver preguntas abiertas).

### 4.4. Lo que no cambia: los bloqueantes

Los problemas graves bloquean el Quality Gate **independientemente de la nota y del tamaño**: secretos reales, inyecciones (`SEC-001`/`SEC-002` críticos), código que no compila o no se puede ejecutar (`AGENT-001` a `AGENT-003`) y funciones de complejidad crítica (`COMP-001` críticos). Que algo sea grave no depende de cuántas líneas tenga el repo.

### 4.5. `qeval check`: medir el cambio, no el repo

Di Biase et al. (2019) adaptaron el modelo SIG a cambios: el **Delta Maintainability Model** mide **qué proporción del código que toca un cambio está en franjas de riesgo bajo**, antes y después. Encaja con `qeval check`, que hoy compara hallazgos entre la base y el árbol de trabajo: con perfiles de riesgo podría decir "este cambio deja el 30% del código que toca en riesgo alto (antes, el 10%)". La librería PyDriller tiene una [implementación abierta](https://pydriller.readthedocs.io/en/2.7/deltamaintainability.html) (`dmm_unit_size`, `dmm_unit_complexity`, `dmm_unit_interfacing`).

### 4.6. Versionar el modelo

Las notas nuevas no se pueden comparar con las anteriores. El JSON llevaría `scoring_model: "v2"`, y durante una transición qeval podría calcular las dos (`--scoring v1|v2`).

## 5. Herramientas que usan estos modelos

| Herramienta | Enfoque | ¿Normaliza por tamaño? | ¿Umbrales calibrados con datos? | Código abierto | Qué podríamos tomar |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **Sigrid** (Software Improvement Group) | Modelo SIG: perfiles de riesgo por propiedad, de 1 a 5 estrellas frente a un *benchmark*; certificado por TÜViT y basado en la ISO 25010; recalibrado cada año | Sí (porcentajes de código) | Sí, con su *benchmark* privado | No | El modelo entero (4.1–4.3) |
| **Better Code Hub** (SIG) | Versión gratuita del modelo SIG en 10 pautas | Sí | Sí | No | — Cerró el 31 de diciembre de 2022 |
| **SonarQube** (SonarSource) | Nota de mantenibilidad A–E a partir del *technical debt ratio*: minutos estimados para corregir los hallazgos ÷ coste estimado de escribir el código. Por defecto: A ≤ 5%, B ≤ 10%, C ≤ 20%, D ≤ 50%, E > 50%. Inventó la complejidad cognitiva | Sí (ratio de deuda) | No: umbrales fijos | Edición Community | La complejidad cognitiva; el ratio de deuda (qeval ya lo calcula como `tdr_percent`) |
| **CodeScene** | *Code Health* de 1 a 10 a partir de 25–30 "biomarcadores" (olores de código) ponderados; ponderación calibrada con cientos de bases de código. Lo combina con el historial de git (*hotspots*: código complejo que cambia mucho) | Sí: la nota del proyecto es la media de los archivos ponderada por líneas de código | Sí (ponderación) | No | Priorizar por *hotspots* (qeval ya mide el *churn* de git para la deuda) |
| **Code Climate Quality → Qlty** | 10 comprobaciones (tamaño de métodos y archivos, argumentos, retornos, anidamiento, complejidad, duplicación); nota A–F por archivo según el tiempo de corrección y ratio de deuda en el repo. Qlty, su sucesor, usa 8 comprobaciones | Sí (ratio de deuda) | No: umbrales fijos | No: la CLI de Qlty es de código disponible (BSL 1.1, pasa a GPL con retraso) | Poco nuevo: es un modelo de hallazgos como el actual |
| **GitHub Code Quality** | Notas de mantenibilidad y fiabilidad según la presencia y la severidad de los hallazgos: un hallazgo de nivel *error* limita la nota | No | No | No | La regla de que la severidad máxima limita la nota se parece a nuestros bloqueantes. Su documentación avisa de que el código generado empeora la nota sin motivo (lo que resolvimos con `skip_generated`) |
| **PyDriller** | Implementación abierta del *Delta Maintainability Model* sobre commits | Sí | Usa las franjas de SIG | Sí | El cálculo de 4.5 para `qeval check` |
| **Lizard**, **Radon** | Calculadoras de métricas: complejidad ciclomática multilenguaje (Lizard), CC, MI y Halstead para Python (Radon) | No dan nota | — | Sí | Referencia para validar nuestras métricas |

**Conclusión:** el modelo que proponemos es, en esencia, el de SIG/Sigrid. Es el más fundamentado y el único con certificación ISO, pero es privado, igual que su *benchmark*. La única versión gratuita (Better Code Hub) cerró en 2022. Ninguna herramienta abierta da una nota de proyecto con perfiles de riesgo calibrados, así que ese sería el aporte de qeval. Las demás herramientas usan modelos de deuda (SonarQube, Code Climate/Qlty) o de olores ponderados (CodeScene), más parecidos al actual de qeval.

## 6. Preguntas abiertas

1. **¿Ciclomática o cognitiva** para la complejidad de unidades? La ciclomática tiene más historia y franjas publicadas; la cognitiva se ajusta mejor a "cuesta entenderla".
2. **El conjunto de referencia:** ¿qué repositorios, cuántos por lenguaje, y cómo evitamos sesgos (solo proyectos populares, solo librerías)? ¿Un conjunto por lenguaje o uno común?
3. **Tipado, docstrings, código muerto y APIs obsoletas:** ¿siguen puntuando (como propiedad aparte) o pasan a ser solo hallazgos?
4. **Pesos de la nota global:** ¿se mantiene el 25/30/20/25 o se deriva de la correspondencia con la ISO?
5. **Escala de la nota:** ¿0–100 y A–F como ahora, o estrellas 1–5 como SIG?
6. **Complejidad esencial:** ¿permitimos marcar módulos de dominio difícil (`[scan] essential_complexity = ["calculations/**"]`) para que se evalúen aparte, o es una puerta abierta a esconder problemas?
7. **Transición:** ¿cuánto tiempo conviven `v1` y `v2`?

## 7. Referencias

Todas comprobadas el 16 de diciembre de 2026. Donde el texto original no es de acceso libre, se enlaza el DOI o la ficha de la editorial; si hay una copia de los autores, también.

**Normas**

- ISO/IEC 25010:2023. *Systems and software engineering — Systems and software Quality Requirements and Evaluation (SQuaRE) — Product quality model*. Segunda edición, noviembre de 2023; sustituye a la de 2011. [Ficha en iso.org](https://www.iso.org/standard/78176.html). La norma es de pago; la lista de subcaracterísticas de mantenibilidad (modularidad, reusabilidad, analizabilidad, modificabilidad y testabilidad) está comprobada con fuentes secundarias, como [QMII: Improving Software Maintainability with ISO/IEC 25010:2023](https://www.qmii.com/improving-software-maintainability-with-iso-iec-250102023-and-square/).
- ISO/IEC/IEEE 24765:2017. *Systems and software engineering — Vocabulary*. Sus definiciones se consultan gratis en [SEVOCAB](https://www.computer.org/sevocab). La definición de mantenibilidad de la sección 2 está comprobada con una fuente secundaria ([manual de referencia de Squoring](https://support.squoring.com/documentation/16.3/reference_manual/ch07s196.html)); 24765 recoge también otras acepciones.

**Publicaciones**

- McCabe, T. J. (1976). A Complexity Measure. *IEEE Transactions on Software Engineering*, SE-2(4), 308–320. [doi:10.1109/TSE.1976.233837](https://doi.org/10.1109/TSE.1976.233837) · [copia en PDF](https://www.cs.mtsu.edu/~untch/6050/private/McCabe1976.pdf).
- Halstead, M. H. (1977). *Elements of Software Science*. Nueva York: Elsevier North-Holland. ISBN 0-444-00205-7 (tapa dura) / 0-444-00215-4 (rústica). [Ficha en BibBase](https://bibbase.org/network/publication/halstead-elementsofsoftwarescience-1977).
- Stevens, W. P., Myers, G. J. y Constantine, L. L. (1974). Structured design. *IBM Systems Journal*, 13(2), 115–139. [doi:10.1147/sj.132.0115](https://doi.org/10.1147/sj.132.0115) · [ficha en DBLP](https://dblp.uni-trier.de/rec/journals/ibmsj/StevensMC74.html).
- Brooks, F. P. (1987). No Silver Bullet — Essence and Accidents of Software Engineering. *IEEE Computer*, 20(4), 10–19. [doi:10.1109/MC.1987.1663532](https://doi.org/10.1109/MC.1987.1663532) · [copia en PDF](https://www.cs.dartmouth.edu/~cs50/Reading/NoSilverBullet.pdf). Una primera versión apareció en las actas de la *IFIP Tenth World Computing Conference* (1986).
- Oman, P. y Hagemeister, J. (1992). Metrics for assessing a software system's maintainability. *Proceedings of the Conference on Software Maintenance (ICSM 1992)*. [doi:10.1109/ICSM.1992.242525](https://doi.org/10.1109/ICSM.1992.242525).
- Coleman, D., Ash, D., Lowther, B. y Oman, P. (1994). Using metrics to evaluate software system maintainability. *IEEE Computer*, 27(8), 44–49. [doi:10.1109/2.303623](https://doi.org/10.1109/2.303623).
- Chidamber, S. R. y Kemerer, C. F. (1994). A Metrics Suite for Object Oriented Design. *IEEE Transactions on Software Engineering*, 20(6), 476–493. [doi:10.1109/32.295895](https://doi.org/10.1109/32.295895) · [IEEE Xplore](https://ieeexplore.ieee.org/abstract/document/295895).
- El Emam, K., Benlarbi, S., Goel, N. y Rai, S. N. (2001). The Confounding Effect of Class Size on the Validity of Object-Oriented Metrics. *IEEE Transactions on Software Engineering*, 27(7), 630–650. [doi:10.1109/32.935855](https://doi.org/10.1109/32.935855).
- Heitlager, I., Kuipers, T. y Visser, J. (2007). A Practical Model for Measuring Maintainability. *6th International Conference on the Quality of Information and Communications Technology (QUATIC 2007)*, 30–39. [IEEE Xplore](https://ieeexplore.ieee.org/document/4335232) · [copia de los autores](https://www.di.uminho.pt/~joost/publications/HeitlagerKuipersVisser-Quatic2007.pdf).
- Alves, T. L., Ypma, C. y Visser, J. (2010). Deriving metric thresholds from benchmark data. *26th IEEE International Conference on Software Maintenance (ICSM 2010)*. [doi:10.1109/ICSM.2010.5609747](https://doi.org/10.1109/ICSM.2010.5609747).
- Visser, J., Rigal, S., van der Leek, R., van Eck, P. y Wijnholds, G. (2016). *Building Maintainable Software*. O'Reilly. Apéndice A: [How SIG Measures Maintainability](https://www.oreilly.com/library/view/building-maintainable-software/9781491955987/app01.html).
- Campbell, G. A. (2018). Cognitive Complexity: An Overview and Evaluation. *Proceedings of the 2018 International Conference on Technical Debt (TechDebt 2018)*, 57–58. [doi:10.1145/3194164.3194186](https://doi.org/10.1145/3194164.3194186). Definición completa en el [white paper de SonarSource](https://www.sonarsource.com/resources/cognitive-complexity/); véase también [Cognitive Complexity, because testability ≠ understandability](https://www.sonarsource.com/blog/cognitive-complexity-because-testability-understandability/).
- di Biase, M., Rastogi, A., Bruntink, M. y van Deursen, A. (2019). The Delta Maintainability Model: Measuring Maintainability of Fine-Grained Code Changes. *2019 IEEE/ACM International Conference on Technical Debt (TechDebt 2019)*, 113–122. [doi:10.1109/TechDebt.2019.00030](https://doi.org/10.1109/TechDebt.2019.00030) · [informe técnico](https://pure.tudelft.nl/ws/files/53625006/deltamaintainability_techreport.pdf).

Fuentes sobre las herramientas (consultadas el 16 de diciembre de 2026):

- SIG: [Maintainability Model 2024 update](https://www.softwareimprovementgroup.com/maintainability-model-2024-update/); cierre de Better Code Hub: [anuncio de SIG](https://www.softwareimprovementgroup.com/?p=14678); calibración de franjas de 2011: [presentación de T. Alves](https://webarchive.di.uminho.pt/wiki.di.uminho.pt/twiki/pub/Personal/Tiago/Publications/2011-07-20_HASLab_UMinho.pdf); reparto de estrellas: [Standardized code quality benchmarking for improving software maintainability](https://link.springer.com/doi/10.1007/s11219-011-9144-9).
- SonarQube: [Metrics definition](https://docs.sonarsource.com/sonarqube-server/user-guide/code-metrics/metrics-definition/); escala de la nota de mantenibilidad: [parámetro `sonar.technicalDebt.ratingGrid`](https://docs.sonarsource.com/sonarqube-server/instance-administration/analysis-functions/metrics-parameters) y su valor por defecto `0.05,0.1,0.2,0.5` en la [API de plugins](https://javadocs.sonarsource.org/8.9.0.43852/constant-values.html).
- CodeScene: [Code Health](https://codescene.io/docs/guides/technical/code-health.html) (incluye la media ponderada por líneas) y [Code biomarkers](https://codescene.com/blog/code-biomarkers).
- Code Climate: [How are maintainability ratings calculated?](https://docs.codeclimate.com/docs/ratings); Qlty: [Maintainability metrics](https://docs.qlty.sh/cloud/maintainability/metrics) y [Product comparison](https://docs.qlty.sh/migration/comparison); licencia: [The Qlty CLI is Fair Source](https://qlty.sh/blog/qlty-cli-is-fair-source).
- GitHub Code Quality: [Metrics and ratings](https://docs.github.com/en/code-security/reference/code-quality/metrics-and-ratings).
- PyDriller: [Delta Maintainability](https://pydriller.readthedocs.io/en/2.7/deltamaintainability.html).
