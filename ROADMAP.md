# Roadmap de KronLLM

**La meta:** alguien necesita un modelo de lenguaje en su proyecto, descarga la imagen y le dice a su agente «intégralo». El agente lee [un manual](docs/integrar.md), levanta KronLLM y deja la aplicación respondiendo, sin abrir un navegador.

**Hoy** no se puede: no hay servidor. **Siguiente:** T1-05.

## Qué falta para llegar

Revisión del 2026-12-26, con el código de KronLLM, KronDocs, KronFlow y KronLearn delante.

| Falta | Por qué importa | Dónde |
|---|---|---|
| **Un servidor.** Hay cifrado, base de datos, propietario, traducción a tres protocolos y salida de red, pero nada las une | Sin él no hay nada que integrar | E1 |
| **Instalar sin pantalla.** El plan anterior pasaba por un asistente en el navegador | Un agente no puede usarlo | T1-14 |
| **JSON.** `response_format` se rechaza | KronLearn lo envía; muchas aplicaciones también | T1-13 |
| **Un manual que se ejecute solo** en cada cambio | Una guía sin probar deja al agente a medias | T1-15, T1-16 |
| **Saber si un destino es local o externo** | KronLearn y KronFlow no envían datos fuera sin consentimiento | T2-01 |

Lo ya hecho se conserva: sirve entero para la 0.1.

## Etapas

| Etapa | Al terminar se puede… | Versión |
|---|---|---|
| [E0](#e0-cimientos) | Confiar en la base | 0.0 |
| [E1](#e1-un-agente-lo-integra) | Pedir a un agente que lo integre, y que funcione | **0.1** |
| [E2](#e2-los-proyectos-kron-lo-usan) | Usarlo en KronLearn, KronDocs y KronFlow, con más proveedores y consola | 0.2 |
| [E3](#e3-aguanta-fallos) | Seguir respondiendo cuando un proveedor cae | 0.3 |
| [E4](#e4-varios-equipos) | Dar acceso a varios equipos, con presupuesto | 0.4 |
| [E5](#e5-producción) | Operarlo con réplicas | 0.5 |
| [E6](#e6-contrato-estable) | Depender de él | **1.0** |
| [Después](#después-de-la-10) | Lo que pidan los usuarios | 1.x |

El orden es fijo hasta la 1.0. Sin fechas: no hay velocidad medida. El **tamaño** (S, M, L) compara tareas; no son horas. El número de una tarea es su nombre, no su turno: el turno es el de la tabla.

## Quality gates

Los cumple toda etapa antes de cerrarse. Un fallo se arregla o se escribe como límite.

1. **Código y pruebas** en verde, en SQLite y PostgreSQL, y una prueba por cada criterio de aceptación.
2. **Seguridad:** toda ruta clasificada, prueba de fuga de secretos, y las [amenazas](docs/seguridad.md#amenazas-y-controles) de la etapa con la suya.
3. **Contrato:** los SDK oficiales de OpenAI, en Python y JavaScript, contra la imagen.
4. **Imagen** en `amd64` y `arm64`, con SBOM y sin vulnerabilidades críticas sin excepción fechada.
5. **Datos:** migra desde la versión anterior; copia y restauración probadas.
6. **Manual:** cada orden de una guía se ejecuta en la CI contra la imagen.
7. **Pantallas,** si las hay: teclado, contraste y axe, en claro y oscuro, móvil y escritorio.

Las pruebas usan proveedores **simulados**. Las llamadas reales van aparte, con cuentas con tope de gasto. Publicar exige autorización del propietario.

## E0. Cimientos

**Hecho:** T0-01 herramientas, T0-02 [reglas entre módulos](tests/test_architecture.py), T0-04 [imagen](tests/test_image.py) y T0-07 [proveedor simulado](tests/upstream.py). Lo que queda no frena E1.

| ID | Queda | Tamaño |
|---|---|---|
| T0-03 | Proteger `develop` y `main` ([P-03](docs/decisiones.md#pendientes-del-propietario)). La CI ya funciona | S |
| T0-05 | Medir el plano de datos en un equipo sin otra carga, con el [programa](tests/bench_data_plane.py) ya escrito. E1 sigue con FastAPI y `httpcore2`, que hay que añadir al programa: hoy mide `httpx`; el resultado confirma o cambia [ADR-02](docs/decisiones.md#adr-02), antes de la 1.0 | S |
| T0-06 | Repetir las pruebas del [modelo canónico](docs/arquitectura.md#modelo-canónico) con respuestas grabadas de proveedores reales (P-04) | M |

## E1. Un agente lo integra

**Se nota en que** un agente sin contexto recibe un proyecto con Docker y la frase «integra KronLLM», y la aplicación acaba respondiendo.

Así debe quedar el camino. Es el **diseño**, todavía no funciona:

```bash
docker compose up -d --wait                            # un contenedor, sin nada más
docker compose exec -T kronllm kronllm apply           # lee kronllm.toml: proveedor y alias
docker compose exec -T kronllm kronllm keys create app # escribe la clave, y solo la clave
```

**Hecho:** T1-01 [configuración y cifrado](tests/test_core.py), T1-02 [organización por defecto](tests/test_tenancy.py), T1-03 [propietario](tests/test_installation.py) y [sesión](tests/test_access.py), y T1-04 [salida de red protegida](tests/test_net.py), probada con servidores simulados. De T1-08, la [validación de la petición](tests/test_compatible_api.py).

| ID | Tarea | Depende | Terminada cuando | Tamaño |
|---|---|---|---|---|
| T1-05 | Proveedores, credenciales y alias | — | Alta y prueba de conexión como servicios; la credencial entra por archivo, se cifra y no se vuelve a ver; un alias, un destino | M |
| T1-07 | Claves de API | — | Se enseñan una vez; hash, caducidad, alias permitidos; revocar surte efecto en 5 s o menos | M |
| T1-06 | Envío a OpenAI, Groq, Ollama y compatibles | — | Chat, herramientas y embeddings, con y sin streaming; mismas pruebas para los cuatro | M |
| T1-08 | `kronllm serve` | T1-05, T1-06, T1-07 | `/v1/models`, chat y embeddings; cancelar corta al proveedor; límite de tamaño y [cuatro tiempos](docs/arquitectura.md#tiempos-límite); nada se reintenta tras el primer dato | L |
| T1-13 | JSON | T1-08 | `response_format` con `json_object` y `json_schema` llega al proveedor; si el modelo no lo admite, 400 que lo dice | S |
| T1-12 | Registros y salud | T1-08 | JSON sin secretos ni contenido, probado sembrando uno; `live` y `ready`; `X-Request-Id` propio; cambios administrativos auditados | M |
| T1-09 | Consumo | T1-08 | Tokens, latencia y resultado por petición, sin contenido; se consulta con una orden | S |
| T1-14 | Instalar sin pantalla | T1-05, T1-07 | `kronllm apply` crea o actualiza lo que diga `kronllm.toml`; repetirlo no cambia nada; el archivo señala dónde está la credencial, nunca la contiene; con credenciales guardadas, `migrate` ya no crea otra clave maestra, aunque no haya propietario; `kronllm doctor --json` dice qué falla y cómo arreglarlo ([ADR-24](docs/decisiones.md#adr-24)) | M |
| T1-11 | Compose y copia | T1-08, T1-14 | Un servicio y un volumen; arranca a la primera en Windows, macOS y Linux, con Ollama en el equipo o una clave de proveedor; copia y restauración con la clave maestra | M |
| T1-15 | Manual ejecutable | T1-11, T1-13 | La CI ejecuta cada orden de [integrar](docs/integrar.md); ejemplos en Python y JavaScript; `kronllm guide` lo escribe sin clonar el repositorio; cada error trae un código que el manual explica | M |
| T1-16 | Prueba con agentes | T1-15 | Tres proyectos de muestra (Python, Node y uno sin modelos) y tres intentos en cada uno, sin ayuda; se publican el tiempo, los fallos y qué se corrigió en el manual | M |
| T1-17 | Publicar la 0.1 | todas | Imagen firmada, SBOM y ficha de Docker Hub; pendientes P-01, P-03 y P-05 resueltos; autorización del propietario | S |

**«En segundos» se mide, no se promete:** T1-11 mide lo que tarda KronLLM en estar listo y T1-16, lo que tarda el agente.

## E2. Los proyectos Kron lo usan

**Se nota en que** los tres proyectos responden a través de KronLLM, sus pruebas pasan y volver atrás es cambiar variables. Cambiar cada repositorio necesita su permiso. Los archivos exactos, en [integrar](docs/integrar.md#proyectos-kron).

| ID | Tarea | Depende | Terminada cuando | Tamaño |
|---|---|---|---|---|
| T2-01 | Frontera de datos | — | Todo destino es `local` o `external`; una clave limitada a `local` no llega a un externo por ningún alias ([ADR-10](docs/decisiones.md#adr-10)) | S |
| T2-02 | Piloto en KronLearn | T2-01 | Solo con entorno; su modo JSON funciona; sin consentimiento, nada sale | S |
| T2-03 | Piloto en KronDocs | T2-01 | Su administración deja elegir `openai_compatible`, que hoy solo leen sus servicios; chat con streaming y agentes con herramientas | M |
| T2-04 | Piloto en KronFlow | T2-01 | Su dirección pasa a ser configurable; se respeta `allow_external_ai_transfer` | M |
| T2-05 | Conexión desde KronRAG | — | Chat y embeddings, con `dimensions` y `encoding_format` | S |
| T2-06 | Anthropic | — | La [traducción](providers/messages.py) existente envía y recibe; razonamiento intacto; tokens de caché contados | M |
| T2-07 | Gemini | — | Igual con la [suya](providers/gemini.py); se decide entre `generateContent` e Interactions | M |
| T2-08 | Azure OpenAI, Mistral, DeepSeek, Hugging Face, vLLM y LM Studio | — | Un archivo de datos por proveedor y su prueba, sin tocar el núcleo | M |
| T2-09 | Capacidades | T2-06 | Se sabe qué admite cada modelo y de dónde sale el dato; [lo no admitido](docs/arquitectura.md#parámetros-no-admitidos) se rechaza o se avisa; lo que no cabe en el contexto no se envía | M |
| T2-10 | Consola mínima | — | Proveedores, alias, claves y consumo; la primera respuesta sin terminal; claro y oscuro | L |
| T2-11 | Ejemplos en Java, .NET, Go y LangChain | — | Cada uno se ejecuta en la CI contra la imagen | M |

## E3. Aguanta fallos

**Se nota en que** se apaga un proveedor bajo carga y la aplicación sigue respondiendo, sin pagar dos veces. Sustituye las cadenas de respaldo que KronLearn mantiene por su cuenta.

| ID | Tarea | Depende | Terminada cuando | Tamaño |
|---|---|---|---|---|
| T3-01 | Alias con varios destinos | — | Prioridad y peso; publicar y volver atrás; permiso y frontera comprobados en cada destino | M |
| T3-02 | Reintentos y fallback | T3-01 | Cada fila de [la tabla](docs/arquitectura.md#qué-se-reintenta) tiene su prueba; dos como máximo; cada intento, contado | L |
| T3-03 | Cortes | T3-02 | Abre, prueba y cierra por destino; cuentan también las respuestas vacías o que incumplen el esquema; una sola clave no lo abre para las demás | M |
| T3-04 | Ritmo y concurrencia | — | Por clave y destino; `retry-after` en el 429 | M |
| T3-05 | Duplicados | T3-02 | Con `Idempotency-Key`, de varias simultáneas solo una llega al proveedor; la misma clave con otro cuerpo es 422 | S |

## E4. Varios equipos

**Se nota en que** dos organizaciones comparten la instancia sin verse, y cien peticiones simultáneas no superan un presupuesto.

| ID | Tarea | Depende | Terminada cuando | Tamaño |
|---|---|---|---|---|
| T4-01 | Roles y permisos | — | Una sola decisión, que deniega por defecto; nadie concede lo que no tiene | L |
| T4-02 | Varias organizaciones y proyectos | T4-01 | La prueba de cruce recorre todas las rutas y listados | M |
| T4-03 | Entrar con OpenID Connect | T4-01 | KronIAM y otro proveedor; el propietario local sigue entrando | M |
| T4-04 | Precios con versión | — | Origen y vigencia; lo desconocido no es cero | M |
| T4-05 | Presupuestos | T4-04 | Reserva previa por organización, proyecto y clave; exactos en los dos motores | L |
| T4-06 | Avisos de consumo | T4-05 | Correo o webhook firmado, una vez por umbral | S |
| T4-07 | Mínimos de la organización | T4-02 | Modelos, frontera y topes que un proyecto solo puede endurecer | M |
| T4-08 | API de administración y auditoría | T4-01 | Lo mismo que la consola; historial con filtros y exportación | M |
| T4-09 | Panel de consumo y zona de pruebas | T4-04 | Por proyecto, modelo y proveedor; CSV; comparar dos modelos | M |

## E5. Producción

**Se nota en que** una de tres réplicas se detiene bajo carga y no se pierde ningún registro confirmado.

| ID | Tarea | Depende | Terminada cuando | Tamaño |
|---|---|---|---|---|
| T5-01 | Procesos separados | — | `gateway` no contiene la consola; un solo `worker` activo | M |
| T5-02 | Réplicas con Valkey o Redis | T5-01 | Límites y cortes compartidos; sin él, la segunda réplica no arranca y dice por qué | L |
| T5-03 | Métricas y trazas | — | Prometheus y OpenTelemetry; sin contenido, probado; un colector caído no frena nada | M |
| T5-04 | Retención | T5-01 | Plazos por tipo de dato; se comprueba que desaparece | S |
| T5-05 | Actualizar y recuperar | — | De la 0.1 a esta; de SQLite a PostgreSQL; restaurar en vacío | M |
| T5-06 | Carga | T5-02 | Método, equipo y latencia añadida publicados | M |
| T5-07 | Kubernetes | T5-02 | Manifiestos probados en CI; parar no corta un stream | M |

## E6. Contrato estable

| ID | Tarea | Terminada cuando | Tamaño |
|---|---|---|---|
| T6-01 | Contrato 1.0 | Lo que no cambia, por escrito y con prueba | S |
| T6-02 | Segunda prueba con agentes | La de T1-16, con más lenguajes y con agentes de varios fabricantes | M |
| T6-03 | Revisión de seguridad | Cada amenaza con su evidencia; lo pendiente, publicado | M |
| T6-04 | Página del proyecto | Capturas reales y ninguna cifra inventada | S |
| T6-05 | Publicar la 1.0 | Autorización del propietario | S |

## Después de la 1.0

Primero los guardrails, por decisión del propietario; el resto, cuando alguien lo pida. Se detallan al empezarlos.

| Tema | Incluye |
|---|---|
| **Guardrails y privacidad** | Reglas de entrada y salida que bloquean si fallan, datos personales, inyección, direcciones en la salida, citas comprobadas |
| **Más protocolos** | Responses sin estado; recibir Anthropic Messages; una API nativa con ruta y costo; Bedrock, Vertex y Cohere; rerank |
| **Prompts y evaluaciones** | Versiones, promoción, conjuntos de casos y costo por respuesta aprobada |
| **Otras modalidades** | Imágenes, audio, lotes y trabajo asíncrono |
| **Ahorro** | Caché de prefijos del proveedor, exacta y semántica |
| **Identidad** | Tokens de persona y de servicio de KronIAM; gestores de secretos externos |
| **Agentes** | Servidor MCP de solo lectura: modelos, consumo y estado |

**Fuera:** ejecutar herramientas, agentes, RAG, entrenar o alojar modelos y lógica de negocio.

## Riesgos

| Riesgo | Respuesta |
|---|---|
| Demasiado alcance para un solo mantenedor | Se recorta la etapa, no un gate. Cada una deja algo que funciona |
| Los proveedores cambian sus API | Cada diferencia vive en su adaptador o su archivo de datos |
| Un fallo en lo que guarda credenciales | La corrección va antes que cualquier función, con aviso publicado |
| Un agente improvisa donde el manual calla | Cada fallo de T1-16 se corrige en el manual o en el mensaje de error |
