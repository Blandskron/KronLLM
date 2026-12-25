# Roadmap de KronLLM

**Estado:** E0 sin cerrar y E1 empezada, sin funciones todavía. **Siguiente:** T1-04 y, en un equipo sin otra carga, T0-05. Sin fechas: no hay velocidad medida. Los puntos son Fibonacci relativos, **no horas ni compromisos**.

## Orden

| Etapa | Al terminar se puede… | Versión | Clase | Puntos |
|---|---|---|---|---|
| [E0](#e0-cimientos) | Confiar en la base: CI, imagen y dos decisiones medidas | 0.0 | Esencial | 34 |
| [E1](#e1-primer-recorrido) | Instalar, registrar un proveedor, crear una clave y conversar con un modelo | 0.1 | Esencial | 63 |
| [E2](#e2-proveedores-y-capacidades) | Cambiar de proveedor sin tocar la aplicación | 0.2 | Esencial | 42 |
| [E3](#e3-enrutamiento-y-resiliencia) | Seguir funcionando cuando un proveedor falla | 0.3 | Esencial | 44 |
| [E4](#e4-organizaciones-acceso-y-costos) | Dar acceso a varios equipos con presupuesto | 0.4 | Esencial | 60 |
| [E5](#e5-operación) | Operarlo en producción, con réplicas | 0.5 | Esencial | 39 |
| [E6](#e6-estabilización) | Depender de él: contrato congelado | **1.0** | Esencial | 29 |
| [E7](#e7-nube-y-responses) | Usar Bedrock, Vertex, Cohere y Responses | 1.1 | Avanzada | 37 |
| [E8](#e8-prompts-y-evaluaciones) | Versionar y evaluar prompts | 1.2 | Avanzada | 40 |
| [E9](#e9-guardrails-y-privacidad) | Filtrar, anonimizar y comprobar respuestas | 1.3 | Avanzada | 55 |
| [E10](#e10-modalidades-y-trabajo-asíncrono) | Imágenes, audio y lotes | 1.4 | Avanzada | 37 |
| [E11](#e11-caché-y-optimización) | Ahorrar con caché | 1.5 | Avanzada | 21 |
| [E12](#e12-experimentos) | Probar MCP y enrutado aprendido | — | Experimental | 26 |

```mermaid
flowchart LR
  E0 --> E1 --> E2 --> E3 --> E4 --> E5 --> E6
  E6 --> E7
  E6 --> E8
  E6 --> E9
  E6 --> E10
  E6 --> E11
  E9 --> E12
```

Hasta la 1.0 el orden es fijo. Después, E9 va primero ([ADR-21](docs/decisiones.md#adr-21)); el resto se elige **por demanda**. E7 a E11 no dependen entre sí, salvo tareas señaladas.

**Lo mínimo útil es E1.** Cumple el [criterio de éxito](#criterio-de-éxito) con un proveedor. Si hubiera que parar, cada etapa deja un producto que funciona.

## Quality gates

Los cumple **toda** etapa antes de cerrarse. Un fallo se arregla o se escribe como límite; no se omite.

| Gate | Exige |
|---|---|
| G1 Código | Formato, análisis estático y tipos sin errores. Dirección de dependencias comprobada |
| G2 Pruebas | Unidad, integración y contrato en verde, en SQLite y PostgreSQL. Cada criterio de aceptación tiene una prueba enlazada |
| G3 Seguridad | Toda ruta clasificada; pruebas de cruce y de fuga de secretos; amenazas de la etapa con su prueba en [seguridad](docs/seguridad.md#amenazas-y-controles) |
| G4 Contrato | OpenAPI sin cambios incompatibles no declarados; SDK oficiales de OpenAI en Python y JavaScript contra la imagen |
| G5 Imagen | `amd64` y `arm64` construidas y probadas; SBOM; ninguna vulnerabilidad crítica sin excepción fechada |
| G6 Datos | Migra desde la versión anterior con datos; copia y restauración probadas |
| G7 Interfaz | Teclado, contraste y axe en claro y oscuro, en móvil y escritorio. No se declara conformidad WCAG |
| G8 Documentación | Enlaces válidos; cada guía ejecutada contra la imagen; `CHANGELOG` y estado al día |

- G4 a G8 se aplican desde que existe lo que miden; en E0, solo G1, G2, G3 y G5.
- Las pruebas usan proveedores **simulados**. Las llamadas reales van en un trabajo aparte, con cuentas con tope de gasto, y nunca bloquean un pull request de un fork.
- Publicar una versión estable exige autorización del propietario.

## Prioridades de la auditoría

El 2026-12-23 se contrastó el diseño con una matriz de seguridad, veracidad, costo, resiliencia y observabilidad para gateways de modelos. **Todavía no se envía ninguna petición**, así que casi todo son diseños por construir, no fallos en marcha. La prioridad ordena dentro de cada etapa; no la cambia.

| Prioridad | Qué falta | Diseño | Tareas |
|---|---|---|---|
| **P0** Seguridad | Un mínimo de la organización que ningún proyecto rebaje; qué ocurre si un guardrail falla; direcciones y credenciales en la salida | [ADR-21](docs/decisiones.md#adr-21) | T4-12, T9-01, T9-02, T9-07, T9-08 |
| **P0** Veracidad | Comprobar que una cita existe; medir si una afirmación tiene respaldo | [ADR-22](docs/decisiones.md#adr-22) | T9-09, T9-10 |
| **P1** Resiliencia | Forma de la espera entre reintentos; cada tiempo límite; tope por petición; cortes por respuestas inútiles | [Reintentos](docs/arquitectura.md#qué-se-reintenta), [tiempos](docs/arquitectura.md#tiempos-límite), [cortes](docs/arquitectura.md#cortes) | T1-08, T3-04, T3-05, T3-10, T4-05 |
| **P1** Contratos | JSON Schema declarado y comprobado; atributos exactos de las trazas | [Observabilidad](docs/arquitectura.md#observabilidad) | T2-03, T3-10, T5-04 |
| **P2** Costo | Costo por respuesta aprobada; caché de prefijos; lotes y nivel *flex* | [ADR-23](docs/decisiones.md#adr-23) | T4-04, T8-08, T10-03, T10-06, T11-03, T12-03 |

## E0. Cimientos

- **Objetivo observable:** un cambio que rompe tipos, dependencias o imagen no se puede fusionar.
- **Riesgo:** alargarla. No incluye ninguna función.
- **Hecho:** T0-01, T0-02 ([prueba](tests/test_architecture.py)), T0-04 ([imagen](tests/test_image.py), [control](deploy/check_image.py)) y T0-07 ([simulador](tests/upstream.py)). **A medias:** T0-03, con la [CI](.github/workflows/ci.yml) en marcha y sin proteger las ramas (P-03); y T0-06, con el [modelo](docs/arquitectura.md#modelo-canónico) probado con ejemplos publicados, no con respuestas grabadas (P-04). **Pendiente:** T0-05, con el [programa de medida](tests/bench_data_plane.py) escrito y sin resultados válidos.

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T0-01 | Repositorio y herramientas | — | `uv sync`, `ruff`, `mypy` y `pytest` en Windows y Linux; versiones con hash | 3 |
| T0-02 | Arquitectura comprobada | T0-01 | Una importación en dirección prohibida rompe la suite; `protocol` y `providers` no importan Django ni FastAPI | 3 |
| T0-03 | CI y protección de ramas | T0-01 | Acciones por SHA, permisos mínimos, detección de secretos; `develop` y `main` solo por PR (P-03) | 5 |
| T0-04 | Imagen multiarquitectura | T0-01 | Sin privilegios, `--read-only`, SBOM; el escáner corre sin credenciales; se construye y no se publica | 5 |
| T0-05 | Spike: plano de datos | T0-01 | En un equipo **sin otra carga**, Django asíncrono frente a FastAPI, y `httpx` frente a `aiohttp`, con 300 streams y el mismo proveedor simulado: CPU por stream, primer token y memoria. Confirma o cambia ADR-02 y ADR-05 | 5 |
| T0-06 | Spike: modelo canónico | T0-02 | Texto, herramientas, imagen, razonamiento y streaming, de ida y vuelta, en Chat Completions, Messages y Gemini con respuestas grabadas. Lo que se pierde queda en una tabla | 8 |
| T0-07 | Proveedor simulado | T0-01 | Reproduce éxito, streaming, 429, 5xx, corte a mitad, lentitud y respuesta gigante; lo usan todas las pruebas | 5 |

## E1. Primer recorrido

- **Objetivo observable:** una persona ajena levanta la imagen, registra Ollama u OpenAI, crea una clave y recibe una respuesta en streaming con el SDK de OpenAI.
- **Depende de:** E0. **Riesgo:** construir de más; un alias tiene aquí un solo destino.
- **Hecho:** T1-01 ([pruebas](tests/test_core.py)), T1-02 ([pruebas](tests/test_tenancy.py)) y T1-03 ([instalación](tests/test_installation.py), [sesión](tests/test_access.py)), sin pantallas: son de T1-10. **Empezada:** T1-08, solo la [validación de la petición](tests/test_compatible_api.py).

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T1-01 | Configuración, clave maestra y cifrado | T0-02 | Claves por propósito; un cifrado movido no se abre; rotación; sin valores por defecto inseguros | 5 |
| T1-02 | Organización y proyecto por defecto | T1-01 | Clave no nula; una consulta sin acotar falla en pruebas | 3 |
| T1-03 | Primer propietario y sesión | T1-02 | Código de un uso; con 20 intentos simultáneos nace uno; límite de intentos; recuperación por terminal | 8 |
| T1-04 | Salida de red protegida | T0-07 | Sin redirecciones, IP fijada, metadatos de nube bloqueados; red privada solo autorizada | 5 |
| T1-05 | Proveedores, credenciales y modelos | T1-01, T1-04 | Alta, prueba de conexión, activar y desactivar; la credencial no se vuelve a ver | 5 |
| T1-06 | Adaptador compatible: OpenAI, Ollama y genérico | T0-06, T1-04 | Chat y embeddings, con y sin streaming; pasa el conjunto de contrato | 5 |
| T1-07 | Claves de API | T1-02 | Se enseñan una vez; hash, caducidad, revocación en 5 s o menos; alias permitidos | 5 |
| T1-08 | Plano de datos | T1-06, T1-07 | `/v1/models`, chat y embeddings; cancelar corta al proveedor; tamaño y los [cuatro tiempos](docs/arquitectura.md#tiempos-límite), cada uno con su prueba; nada tras el primer dato | 8 |
| T1-09 | Registro de consumo | T1-08 | Tokens, latencia y resultado por petición, sin contenido; distingue informado de estimado | 3 |
| T1-10 | Consola mínima y asistente | T1-03, T1-05, T1-07 | De cero a la primera respuesta sin salir de la consola, con código para copiar; claro y oscuro | 8 |
| T1-11 | Instalación y copia | T1-08 | Compose de un servicio; copia y restauración con la clave maestra; guía seguida por una prueba | 5 |
| T1-12 | Registros, salud, correlación y auditoría base | T1-02 | JSON sin secretos ni cuerpos, probado sembrando uno; `live` y `ready`; `X-Request-Id` propio; todo cambio administrativo, auditado en su transacción | 3 |

## E2. Proveedores y capacidades

- **Objetivo observable:** la misma aplicación, sin cambios, responde con OpenAI, Anthropic, Gemini y un modelo local, con herramientas y JSON Schema.
- **Depende de:** E1. **Riesgo:** las API cambian; pruebas reales periódicas (P-04).

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T2-01 | Registro de capacidades | — | Por modelo y con procedencia; lo desconocido no se supone; comprobación manual con aviso de costo | 5 |
| T2-02 | Parámetros no admitidos | T2-01 | Los de contrato dan 400; los de estilo se omiten con aviso; modo estricto por alias | 3 |
| T2-03 | Herramientas y JSON Schema | T2-01 | Llamadas en paralelo y en streaming; ida y vuelta completa por protocolo; un esquema que el modelo no admite es pérdida de `contract`; `json_object` sin esquema se acepta con aviso | 8 |
| T2-04 | Imágenes de entrada | T2-01 | Solo datos incrustados o URL que descarga el proveedor: KronLLM no descarga | 3 |
| T2-05 | Adaptador Anthropic | T2-03 | Messages nativo; bloques de razonamiento intactos; tokens de caché contados | 5 |
| T2-06 | Adaptador Gemini | T2-03 | Elegido entre `generateContent` e Interactions ([ADR-06](docs/decisiones.md#adr-06)); igual conjunto de contrato que los demás | 5 |
| T2-07 | Azure OpenAI | T2-03 | Despliegues y versiones de API; clave | 3 |
| T2-08 | Perfiles: Mistral, DeepSeek, Groq, Hugging Face, vLLM y LM Studio | T2-02 | Un archivo por perfil, con diferencias y prueba de contrato | 5 |
| T2-09 | Adaptadores externos y guía | T2-05 | Uno de ejemplo, en otro paquete, funciona en una imagen derivada sin tocar el núcleo | 3 |
| T2-10 | Ventana de contexto | T2-01 | Rechaza antes de enviar lo que con seguridad no cabe; no recorta | 2 |

## E3. Enrutamiento y resiliencia

- **Objetivo observable:** se apaga un proveedor bajo carga y la aplicación sigue respondiendo, sin peticiones cobradas dos veces.
- **Depende de:** E2. **Riesgo:** reintentos que amplifican una caída.

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T3-01 | Alias con varios destinos y revisiones | — | Publicar, comparar y volver atrás; permiso en cada destino | 5 |
| T3-02 | Frontera de datos | T3-01 | Local nunca pasa a externo sin declararlo; probado con todas las estrategias | 3 |
| T3-03 | Prioridad y peso | T3-01 | Reparto dentro del margen esperado; decisión explicada en el registro | 3 |
| T3-04 | Clasificación, reintentos y fallback | T3-03 | Cada fila de [la tabla](docs/arquitectura.md#qué-se-reintenta) tiene su prueba; dos reintentos como máximo; espera exponencial con azar, dentro del plazo; `retry-after` manda; cada intento, contado | 8 |
| T3-05 | Cortes y sondas | T3-04 | Por despliegue; abre, prueba y cierra; una sola clave no puede cortarlo para las demás; las sondas no gastan tokens salvo que se active | 5 |
| T3-06 | Ritmo y concurrencia | — | Por clave, aplicación y despliegue; exactos en un proceso; `retry-after` en el 429 | 5 |
| T3-07 | Costo y latencia como estrategia | T3-03 | Los filtros van siempre antes; un modelo sin precio no gana por ser «gratis» | 5 |
| T3-08 | Idempotencia | T3-04 | Simultáneas: una sola llega al proveedor; otro cuerpo, 422 | 3 |
| T3-09 | API nativa experimental | T3-04 | Requisitos, preferencias, decisión y costo; marcada como experimental | 2 |
| T3-10 | Cortes por calidad | T3-05, T2-03 | Un 200 vacío, `failed` o que incumple el esquema pedido cuenta como fallo de calidad; umbral y ventana propios; desvía lo siguiente, **no reintenta** lo ya cobrado; probado con el simulador | 5 |

## E4. Organizaciones, acceso y costos

- **Objetivo observable:** dos organizaciones comparten la instancia sin verse; una agota su presupuesto con 100 peticiones simultáneas y no lo supera por encima de lo reservado.
- **Depende de:** E3. **Riesgo:** es la etapa más grande; sus tareas se integran por separado.

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T4-01 | Roles y permisos | — | Una decisión, deniega por defecto; nadie concede lo que no tiene; siempre queda un propietario | 8 |
| T4-02 | Varias organizaciones y proyectos | T4-01 | La prueba de cruce recorre todas las rutas y listados | 5 |
| T4-03 | Acceso con OpenID Connect | T4-01 | KronIAM real y otro proveedor; `sub` como clave; el propietario local sigue entrando | 5 |
| T4-04 | Precios con versión | — | Origen y vigencia; entrada, salida, razonamiento, lectura de caché y escritura **según su duración**; lo desconocido no es cero | 5 |
| T4-05 | Presupuestos con reserva | T4-04 | Por organización, proyecto, aplicación, clave y usuario; diarios y mensuales, más un tope por petición; exactos en los dos motores | 8 |
| T4-06 | Alertas de consumo | T4-05 | Umbrales por correo o webhook firmado; una vez por umbral y periodo | 3 |
| T4-07 | Políticas de modelos y valores por defecto | T4-02 | Permitidos y predeterminado por organización, proyecto y aplicación; vale el más restrictivo | 3 |
| T4-08 | Auditoría | T4-01 | Todo cambio en su transacción, sin secretos; filtros y exportación | 3 |
| T4-09 | Panel de consumo, comparación y exportación | T4-04 | Por proyecto, modelo y proveedor; CSV y JSON; tabla junto a cada gráfica | 5 |
| T4-10 | Playground | T4-07 | Con los permisos y presupuesto de quien lo usa; compara dos modelos; respuesta como texto | 5 |
| T4-11 | API de administración | T4-01 | Lo mismo que la consola, con los mismos servicios; Swagger y ReDoc locales | 5 |
| T4-12 | Suelo de la organización | T4-07 | Modelos, frontera de datos, salida máxima y esfuerzo; proyecto, alias y clave solo endurecen; probado con combinaciones generadas; rebajarlo exige `org.admin` y queda auditado | 5 |

## E5. Operación

- **Objetivo observable:** con tres réplicas, una se detiene bajo carga y no se pierde ningún registro ya confirmado; los límites siguen siendo exactos.
- **Depende de:** E4.

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T5-01 | Papeles separados | — | `gateway` responde 404 a la consola; un solo `worker` activo | 5 |
| T5-02 | Valkey o Redis para réplicas | T5-01 | Límites y cortes compartidos; sin él, la segunda réplica no arranca y dice por qué | 8 |
| T5-03 | Métricas y alertas | — | Prometheus con etiquetas acotadas; panel y reglas de ejemplo | 3 |
| T5-04 | Trazas | — | OpenTelemetry por OTLP/protobuf; [atributos](docs/arquitectura.md#observabilidad) en un módulo; cola acotada: un colector caído no frena ni una petición; visible en un colector real; sin contenido, probado sembrándolo | 3 |
| T5-05 | Retención | T5-01 | Plazos por tipo y organización; se comprueba que el dato desaparece | 3 |
| T5-06 | Copia, actualización y recuperación | — | Restaurar en vacío; de SQLite a PostgreSQL; actualizar desde 0.1 | 5 |
| T5-07 | Carga y límites publicados | T5-02 | Método y equipo descritos; latencia añadida p50 y p95; fija los objetivos de servicio | 5 |
| T5-08 | Kubernetes | T5-02 | Manifiestos o chart probados en CI con un clúster efímero; parada sin cortar streams | 5 |
| T5-09 | Diagnóstico e incidentes | T5-03 | Paquete de diagnóstico sin secretos; guías para clave filtrada, proveedor caído y gasto anómalo | 2 |

## E6. Estabilización

- **Objetivo observable:** KronFlow funciona a través de KronLLM, y quien nunca lo vio lo integra solo con las guías.
- **Depende de:** E5. **Riesgo:** cambiar KronFlow y KronDocs requiere autorización en sus repositorios.

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T6-01 | Contrato 1.0 | — | Qué no cambia dentro de la versión mayor, por escrito y con prueba; API nativa congelada | 3 |
| T6-02 | Ejemplos: Python, JavaScript, TypeScript, Java, .NET, Go y `curl`, y un framework de agentes | T6-01 | Cada uno se ejecuta en CI contra la imagen | 5 |
| T6-03 | Guía para agentes de código y `llms.txt` | T6-01 | Un agente sin contexto lo añade a un proyecto | 3 |
| T6-04 | Piloto en KronFlow | T6-01 | Sus pruebas pasan; costo comparado con la factura; vuelta atrás con una variable | 5 |
| T6-05 | Piloto en KronDocs | T6-04 | Igual, con chat y embeddings | 3 |
| T6-06 | Revisión de seguridad | — | Cada fila de amenazas con evidencia; lo pendiente, publicado en `SECURITY.md` | 5 |
| T6-07 | Página del proyecto y ficha de Docker Hub | T6-02 | GitHub Pages con capturas reales, sin cifras inventadas | 3 |
| T6-08 | Publicar la 1.0 | todas | Imagen firmada, SBOM y notas; autorización del propietario | 2 |

## E7. Nube y Responses

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T7-01 | Amazon Bedrock | — | Decide protocolo con prueba; clave de API y SigV4; perfiles entre regiones | 8 |
| T7-02 | Vertex AI | — | Cuenta de servicio y token renovado; reutiliza el adaptador Gemini | 5 |
| T7-03 | Entra ID para Azure | — | Sin clave guardada | 3 |
| T7-04 | Cohere y rerank | — | Operación nativa de rerank, con dos proveedores | 5 |
| T7-05 | Responses sin estado | — | SDK oficial; estado no admitido, dicho con un error claro | 8 |
| T7-06 | Tokens de KronIAM en el plano de datos | — | Introspección con audiencia propia; persona suspendida, fuera en 60 s o menos. Servicios, cuando KronIAM los publique | 8 |

## E8. Prompts y evaluaciones

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T8-01 | Plantillas y versiones | — | Variables tipadas; versión inmutable; sin código ejecutable en la plantilla | 5 |
| T8-02 | Ambientes, promoción y rollback | T8-01 | Etiqueta que apunta a una versión; mover y volver atrás es atómico y auditado | 5 |
| T8-03 | Uso por API | T8-02 | Pedir un prompt por nombre y ambiente; el registro dice qué versión se usó | 3 |
| T8-04 | Datasets | — | Importar y exportar; versionados; aviso si llevan datos personales | 5 |
| T8-05 | Evaluaciones | T8-04 | Exactas, por esquema y con modelo juez; costo estimado antes de lanzar, con presupuesto | 8 |
| T8-06 | Comparación y regresión | T8-05 | Varios modelos y versiones; una orden de CI falla si baja del umbral | 8 |
| T8-07 | Promoción condicionada | T8-02, T8-06 | No se promueve sin evaluación aprobada, si el proyecto lo pide | 3 |
| T8-08 | Costo por respuesta aprobada | T8-05 | Costo total, con fallos y reintentos, entre respuestas que pasan; con número de casos y margen de error; sin casos bastantes, no da cifra | 3 |

## E9. Guardrails y privacidad

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T9-01 | Motor de reglas | — | Entrada y salida; observar, avisar o bloquear; si la regla falla o tarda de más, **bloquea** salvo que se declare dejar pasar, y eso se cuenta en una métrica; en streaming, retener la respuesta o avisar tarde: se elige y se documenta | 8 |
| T9-02 | Datos sensibles | T9-01 | Personales y credenciales, en entrada y salida; detectar, ocultar y restaurar en la respuesta; errores medidos en español e inglés | 8 |
| T9-03 | Detección de inyección | T9-01 | Aciertos y falsos positivos publicados; nunca concede ni retira permisos | 5 |
| T9-04 | Salida y herramientas | T9-01, T3-10 | Bloquea lo que incumple el JSON Schema; lista de herramientas permitidas por clave | 5 |
| T9-05 | Servicios externos de moderación | T9-01 | Interfaz con dos implementaciones; el envío de datos a un tercero es explícito | 3 |
| T9-06 | Contenido guardado | — | Opcional por proyecto, cifrado, con plazo y lectura auditada | 5 |
| T9-07 | Suelo y plantillas de guardrails | T9-01, T4-12 | Reglas obligatorias de la organización y plantillas por caso de uso; una plantilla añade o endurece, nunca quita; el registro dice qué regla decidió y de qué nivel | 5 |
| T9-08 | Direcciones en la salida | T9-01 | Lista de dominios permitidos; cubre Markdown, HTML y argumentos de herramientas; no descarga ni consulta a terceros | 3 |
| T9-09 | Citas comprobadas | T9-01, T2-03 | En la API nativa: la aplicación envía documentos con identificador; esquema plano `is_answerable`, `answer` y `cited_doc_ids`; una cita inexistente, o responder sin ninguna, no se entrega como válida | 5 |
| T9-10 | Respaldo por afirmación | T9-09, T8-05 | Opcional por alias; cada afirmación con su nota y su documento; detecta la que mezcla dos fuentes; aciertos y errores publicados; costo dentro del presupuesto | 8 |

## E10. Modalidades y trabajo asíncrono

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T10-01 | Archivos y trabajos | — | Disco o S3; caducidad; reintentar no duplica un trabajo ya enviado | 8 |
| T10-02 | Ejecución asíncrona | T10-01 | Encolar, consultar, cancelar y aviso firmado | 5 |
| T10-03 | Lotes | T10-01 | Del proveedor si existen; si no, propios con límite de ritmo | 8 |
| T10-04 | Generación de imágenes | T10-01 | Dos proveedores; precio por imagen | 5 |
| T10-05 | Transcripción y voz | T10-01 | Dos proveedores; precio por duración o carácter | 8 |
| T10-06 | Nivel *flex* | T4-04 | Lo activa el alias; plazo propio; precio propio; pasar al normal si no hay cupo, solo si el alias lo declara | 3 |

## E11. Caché y optimización

| ID | Tarea | Depende | Criterios de aceptación | Pts |
|---|---|---|---|---|
| T11-01 | Caché exacta | T9-06 | Apagada por defecto; aislada por proyecto y permisos; ahorro medido | 5 |
| T11-02 | Caché semántica | T11-01 | Umbral por alias; tasa de respuestas equivocadas medida antes de recomendarla | 8 |
| T11-03 | Caché de prompts del proveedor | — | Activable por alias; en Anthropic hay que pedirla y hoy no se pide; sin reordenar nada; una conversación conserva su despliegue; lectura, escritura y ahorro neto visibles | 3 |
| T11-04 | Gestores de secretos externos | — | Vault y uno de nube tras la misma interfaz | 5 |

## E12. Experimentos

Apagados por defecto, sin promesa de permanencia. Cada uno termina en **adoptar, repetir o retirar**, con datos.

| ID | Experimento | Pregunta | Pts |
|---|---|---|---|
| T12-01 | Servidor MCP de consulta | ¿Un agente administra mejor preguntando modelos, consumo y estado? | 5 |
| T12-02 | Proxy de servidores MCP con permisos por clave | ¿Dos consumidores lo piden de verdad? Depende de E9 | 13 |
| T12-03 | Enrutado aprendido | ¿Elegir modelo por dificultad baja el costo por respuesta aprobada (T8-08) frente a la mejor regla fija? | 8 |

## Trazabilidad

Cada punto del encargo, dónde se resuelve. Lo que no aparece aquí no está planificado.

| Encargo | Etapa |
|---|---|
| **1.** Investigación, arquitectura y roadmap | Hecho: [investigación](docs/investigacion.md), [arquitectura](docs/arquitectura.md), este documento |
| **2.** OpenAI, Ollama y compatibles | E1 |
| **2.** Anthropic, Gemini, Azure OpenAI, Mistral, DeepSeek, Groq, Hugging Face, vLLM, LM Studio; adaptadores extensibles | E2 |
| **2.** Bedrock, Vertex AI, Cohere | E7 |
| **2.** API compatible · API nativa | E1 · E3, estable en E6 |
| **3.** Chat, texto, embeddings, SSE, ejecución síncrona | E1 |
| **3.** Herramientas, JSON Schema, análisis de imágenes, registro de capacidades, ventana de contexto | E2 |
| **3.** Responses, reranking | E7 |
| **3.** Generación de imágenes, audio, lotes, asíncrono | E10 |
| **4.** Proveedores, credenciales, endpoints, activar modelos, validar conexión, modelos locales | E1 |
| **4.** Alias, versiones y disponibilidad | E1 y E3 |
| **4.** Parámetros y límites · modelos predeterminados | E2 y E3 · E4 |
| **5.** Routing, balanceo, fallback, backoff, cortes, prioridad, concurrencia, sondas, ritmo, duplicados | E3 |
| **5.** Cuotas | E4 |
| **6.** Tokens e historial · costos, presupuestos, alertas, comparación, exportación | E1 · E4 |
| **6.** Retención · caché exacta y semántica | E5 · E11 |
| **7.** Prompts, versiones, datasets, evaluaciones, regresión, promoción, rollback | E8 |
| **8.** Autenticación local, claves con alcances, rotación y revocación | E1 |
| **8.** RBAC, multi-tenant, OIDC, KronIAM, políticas de modelos, auditoría | E4 |
| **8.** OAuth2 y JWT · identidades de servicio | E7 · aplicaciones en E1; con KronIAM, tras su E6 |
| **8.** Guardrails, inyección, anonimización, herramientas, salida, privacidad | E9 |
| **9.** KronFlow, KronDocs, ejemplos por lenguaje, frameworks externos | E6 |
| **9.** KronRAG, KronLearn, Agnara | Por el contrato de E1 y E6; sin tarea propia hasta revisar su código |
| **9.** MCP y A2A | E12 y [ADR-20](docs/decisiones.md#adr-20) |
| **10.** Registros, salud, correlación | E1 |
| **10.** OpenTelemetry, Prometheus, alertas, diagnóstico, incidentes | E5 |
| **11.** Asistente, administrador inicial, claro y oscuro, responsive | E1 |
| **11.** Dashboard, playground, presupuestos, métricas | E4 |
| **12.** Docker, Compose, multiarquitectura, CI/CD, SBOM | E0 y E1 |
| **12.** Kubernetes, migraciones, copia, recuperación | E5; copia básica en E1 |
| **13.** Swagger y ReDoc · Pages, guías y ejemplos | E1 y E4 · E6 |
| **13.** ADR, amenazas, diagramas, `AGENTS`, `CONTRIBUTING`, `SECURITY`, licencia | Hecho; licencia por confirmar (P-01) |

La [auditoría](#prioridades-de-la-auditoría) del 2026-12-23 tiene su propia tabla.

## Criterio de éxito

Se comprueba en cada etapa desde E1, con la imagen y sin ayuda:

1. Descargar y levantar KronLLM con un archivo Compose.
2. Crear el propietario y registrar un proveedor.
3. Generar una clave de API.
4. Usar dos modelos distintos cambiando solo el valor de `model`.
5. Ver en la consola qué se consumió.

En E1 los dos modelos pueden ser del mismo proveedor; desde E2, de proveedores distintos. El tiempo que tarda una persona **se medirá, no se promete**.

## Riesgos del plan

| Riesgo | Señal | Respuesta |
|---|---|---|
| Alcance excesivo para un solo mantenedor | Una etapa crece más de la mitad | Se recorta la etapa; no se baja un gate |
| Los proveedores cambian sus API | Falla la prueba real periódica | Perfil o adaptador aislado; el resto no se toca |
| Un fallo de seguridad en lo que guarda credenciales | Aviso o prueba adversaria | Corrección antes que funciones; aviso publicado |
| Python resulta lento para el plano de datos | T0-05 o T5-07 | Solo cambia `gateway`: el resto no depende de su framework |
| KronDesignSystem es alfa | Cambio incompatible | Copia fijada detrás de piezas propias |
| Dependencia de KronIAM E6 | Sin fecha | Claves de API propias; no bloquea ninguna etapa |
