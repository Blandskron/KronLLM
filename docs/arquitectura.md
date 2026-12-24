# Arquitectura

Estado: `PROPUESTA`, salvo las reglas entre módulos, el [modelo canónico](#modelo-canónico), la [clave maestra](#clave-maestra) y el [primer arranque](#primer-arranque-y-sesión), que ya tienen código y pruebas. Las razones y lo descartado están en [decisiones](decisiones.md); el orden de construcción, en el [roadmap](../ROADMAP.md).

## Alcance

| Dentro | Fuera |
|---|---|
| API única para modelos de cualquier proveedor | Agentes, memoria, planificación y ejecución de herramientas |
| Credenciales, permisos, enrutado, límites, presupuestos | RAG, bases vectoriales y documentos |
| Registro de capacidades y precios | Alojar o entrenar modelos |
| Prompts versionados y evaluaciones | Lógica de negocio y flujos |
| Métricas, trazas, auditoría | Cobro a clientes finales y facturación |

KronLLM **transporta** las llamadas a herramientas; nunca las ejecuta.

## Forma general

**Monolito modular: un repositorio, una imagen y una base de datos** ([ADR-01](decisiones.md#adr-01)). El plano de datos atiende a las aplicaciones; el de control, a quien administra.

```mermaid
flowchart LR
  A[Aplicaciones y agentes] -->|"clave de API"| G
  H[Administradores] -->|"sesión"| C
  subgraph K[Contenedor KronLLM]
    G["Plano de datos<br/>FastAPI: /v1, /kron/v1"]
    C["Plano de control<br/>Django: consola, /api/v1"]
    W["Tareas de fondo"]
    S["Servicios de dominio"]
    G --> S
    C --> S
    W --> S
  end
  S --> DB[(SQLite o PostgreSQL)]
  S --> V[/Volumen: clave maestra/]
  S -. "varias réplicas" .-> R[(Valkey o Redis)]
  G --> P1[Proveedores externos]
  G --> P2[Modelos locales]
  C -. opcional .-> I[KronIAM u otro OIDC]
  K -. opcional .-> O[OpenTelemetry y Prometheus]
```

### Papeles del proceso

| `kronllm serve --role` | Contiene | Cuándo |
|---|---|---|
| `all` (por defecto) | Todo, en un proceso y un puerto | Probar y equipos pequeños |
| `gateway` | Solo el plano de datos. No monta la consola ni sus rutas | Producción: lo que ven las aplicaciones |
| `console` | Consola y API de administración | Producción: red privada |
| `worker` | Tareas periódicas y trabajos | Producción: **una** réplica activa |

Separar papeles no cambia la imagen, la base ni el código.

### Módulos

Cada uno es una carpeta en la raíz, como en KronIAM. Las dependencias van en un solo sentido. [Una prueba](../tests/test_architecture.py) lo comprueba y compara además esta tabla con sus reglas.

| Módulo | Responsabilidad | Puede depender de |
|---|---|---|
| `core` | Configuración, cifrado, salida de red protegida, reloj, errores. Puro: sin Django, FastAPI ni base de datos | — |
| `protocol` | Modelo canónico y sus errores. Puro, y además sin red | — |
| `audit` | Eventos de administración | `core` |
| `tenancy` | Organización, proyecto, aplicación, membresía | `core`, `audit` |
| `access` | Usuarios, sesión, roles, claves de API, decisión única de permiso | `core`, `audit`, `tenancy` |
| `catalog` | Proveedor, credencial, modelo, despliegue, alias, capacidades, precios | `core`, `audit`, `tenancy`, `access` |
| `providers` | Adaptadores: canónico ↔ protocolo del proveedor. Puro | `core`, `protocol` |
| `routing` | Elegir despliegue, reintentar, cortar. Trabaja sobre la instantánea. Puro | `core`, `protocol` |
| `usage` | Consumo, costo, presupuestos y límites | `core`, `protocol`, `audit`, `tenancy`, `access`, `catalog` |
| `gateway` | Plano de datos. Compone los anteriores | `core`, `protocol`, `tenancy`, `access`, `catalog`, `providers`, `routing`, `usage` |
| `installation` | Primer arranque, recuperación, copia | `core`, `protocol`, `audit`, `tenancy`, `access`, `catalog`, `providers`, `routing`, `usage` |
| `console` | Plano de control: pantallas | `core`, `audit`, `tenancy`, `access`, `catalog`, `usage`, `installation` |
| `api` | Plano de control: API de administración | `core`, `audit`, `tenancy`, `access`, `catalog`, `usage`, `installation` |

`config` compone la aplicación y ningún módulo lo importa. Hoy existen él, `core`, con la configuración y el cifrado, `tenancy`, con la organización y el proyecto, `access`, con la cuenta local y la sesión, `installation`, con el primer propietario, y `protocol`, `providers` y `gateway`, solo con la traducción: nada envía peticiones todavía. `prompts`, `evaluations`, `guardrails` y `jobs` llegan después de la 1.0, con sus reglas.

Los módulos **puros** solo dependen entre sí: ni directa ni indirectamente llegan a un framework web o a la base de datos.

### Tecnología

| Pieza | Elección | Motivo |
|---|---|---|
| Lenguaje | Python 3.14 | El de KronIAM; Agnara también lo exige |
| Plano de control | Django 5.2 LTS, DRF, drf-spectacular | Consola, migraciones y patrones ya probados en KronIAM |
| Plano de datos | FastAPI sobre ASGI | Asíncrono, contratos Pydantic y OpenAPI ([ADR-02](decisiones.md#adr-02), pendiente de confirmar con T0-05) |
| Salida HTTP | `httpx` tras una interfaz propia | Sustituible ([ADR-05](decisiones.md#adr-05)) |
| Base de datos | SQLite para probar; PostgreSQL en producción | [ADR-03](decisiones.md#adr-03) |
| Estado compartido | Valkey o Redis, solo con varias réplicas de `gateway` | [ADR-04](decisiones.md#adr-04) |
| Tareas | Papel `worker` con trabajos en la base | Sin Celery ([ADR-16](decisiones.md#adr-16)) |
| Interfaz | Plantillas Django y KronDesignSystem | [ADR-17](decisiones.md#adr-17) |

### Configuración

Solo por entorno. Una variable `KRONLLM_` desconocida impide arrancar: un nombre mal escrito no pasa por valor por defecto.

| Variable | Qué es |
|---|---|
| `KRONLLM_DATA_DIR` | Carpeta de datos, en ruta absoluta. Obligatoria |
| `KRONLLM_DATABASE_URL` | `postgresql://usuario:clave@servidor:puerto/base`. Sin ella, SQLite en la carpeta de datos |
| `KRONLLM_MASTER_KEY_FILE` | Clave maestra montada desde fuera. KronLLM la lee; no la crea ni la rota |
| `KRONLLM_PUBLIC_URL` | Dirección con la que se abre la consola, como `https://llm.example.com`. Con `https`, las cookies exigen conexión cifrada. Sin ella, la consola solo se podrá abrir desde el propio equipo |

### Clave maestra

Un archivo, por defecto `master.key` en la carpeta de datos ([código](../core/master_key.py), [pruebas](../tests/test_core.py), [ADR-13](decisiones.md#adr-13)).

- **No se acepta en una variable de entorno:** se vería al inspeccionar el contenedor.
- **Si falta, KronLLM se detiene.** Solo la crea la instalación: generar otra escondería que lo guardado ya no se abre.
- **Rotar:** se añade una clave nueva, se vuelve a cifrar cada fila y se retira la vieja. Hoy existen las piezas; la orden que recorre las filas llega con las credenciales, en T1-05.

### Primer arranque y sesión

No hay usuario ni contraseña por defecto. Solo quien puede ejecutar órdenes en el servidor decide quién es el propietario ([código](../installation/services.py), [pruebas](../tests/test_installation.py)).

| Orden | Hace |
|---|---|
| `kronllm migrate` | Prepara o actualiza la base. La primera vez, crea la clave maestra; con propietario ya creado, nunca |
| `kronllm setup-code` | Da un código para crear al propietario desde el navegador. Sirve una vez, dura 30 minutos y anula el anterior |
| `kronllm create-owner --email …` | Crea al propietario sin navegador |
| `kronllm recover-owner` | Cambia su contraseña, desbloquea la cuenta y cierra sus sesiones |

- **Nace uno.** Comprobar el código, gastarlo y decidir quién gana es una sola sentencia en la base: con 20 intentos simultáneos, uno.
- **La contraseña** se pide sin mostrarla o se lee de un archivo (`--password-file`); no se admite como argumento. Mínimo 15 caracteres, lo que [NIST](https://pages.nist.gov/800-63-4/sp800-63b.html) exige sin segundo factor, y sin reglas de composición.
- **Intentos:** 10 por cuenta y 50 por dirección cada 15 minutos; 10 para el código, en toda la instancia. Se cuentan en la base, antes de comprobar nada. En IPv6 cuenta la red `/64`.
- **La sesión** dura 12 horas desde que se entra, se use o no. Cambiar la contraseña o desactivar la cuenta la cierra. Toda página exige sesión salvo que declare lo contrario.
- **Falta** la pantalla: el asistente llega en T1-10. Tras un proxy, todas las visitas parecerán venir de él hasta que el servidor sepa leer la dirección real.

## Una petición

```mermaid
sequenceDiagram
  participant A as Aplicación
  participant G as Gateway
  participant S as Instantánea
  participant B as Base de datos
  participant P as Proveedor
  A->>G: POST /v1/chat/completions (alias, clave)
  G->>S: clave → aplicación, proyecto, permisos
  G->>G: validar una vez → modelo canónico
  G->>S: alias → despliegues permitidos y capaces
  G->>B: reservar presupuesto, si lo hay
  G->>P: adaptar y enviar
  alt falla antes del primer dato y es reintentable
    G->>P: siguiente intento o despliegue
  end
  P-->>G: eventos
  G-->>A: eventos traducidos
  G->>B: liquidar: tokens, costo, intentos
```

1. **Instantánea.** Claves, permisos, alias y credenciales se leen de una copia inmutable en memoria que se renueva al cambiar la configuración. Revocar una clave surte efecto en 5 segundos como máximo; en el papel `all`, al momento.
2. **Permiso en cada destino.** Se comprueba en todos los despliegues candidatos, también en los de fallback.
3. **Sin contenido por defecto.** Se registran metadatos, no prompts ni respuestas ([ADR-12](decisiones.md#adr-12)).
4. **Nada tras el primer dato.** Si el stream se corta con contenido ya enviado, se emite un error y se cierra. No se cambia de proveedor a mitad de una respuesta.
5. **Cancelación.** Si la aplicación se desconecta, se corta la conexión con el proveedor y se liquida lo consumido.

### Si falla la base de datos

`/health/ready` responde 503. Las peticiones con presupuesto o límite estricto se rechazan con 503. Las demás siguen con la instantánea y su consumo queda en una cola acotada en memoria; si se llena, también se rechazan. Lo perdido en un corte se cuenta y se publica como métrica.

## Superficies de API

| Ruta | Para | Contrato |
|---|---|---|
| `/v1/…` | Aplicaciones con cualquier SDK de OpenAI | Compatible: subconjunto documentado y probado con los SDK oficiales |
| `/kron/v1/…` | Aplicaciones que quieren lo que OpenAI no expresa: requisitos, decisión de ruta, costo, bloques del proveedor | Nativo, versionado, con OpenAPI |
| `/api/v1/…` | Administrar por programa | DRF, con OpenAPI |
| `/health/live`, `/health/ready`, `/metrics` | Operación | Sin secretos; `/metrics` protegido |

Swagger y ReDoc se sirven desde la imagen, uno por superficie.

### Compatible con OpenAI

| Operación | Etapa |
|---|---|
| `GET /v1/models`: solo lo que la clave puede usar | 0.1 |
| `POST /v1/chat/completions`, con y sin SSE | 0.1 |
| `POST /v1/embeddings` | 0.1 |
| Herramientas, JSON Schema, imágenes de entrada | 0.2 |
| `POST /v1/responses`, sin estado | 1.1 |
| Imágenes, audio, lotes | 1.4 |

Reranking no existe en OpenAI: solo tendrá API nativa (1.1).

- **`model`** es siempre un alias o un modelo permitido. Nunca una URL ni una credencial.
- **Errores** con la forma de OpenAI (`error.message`, `type`, `param`, `code`) y códigos propios estables. El texto original del proveedor no se reenvía tal cual: puede contener datos de la cuenta.
- **Cabeceras de respuesta:** `X-Request-Id`, `X-KronLLM-Model`, `X-KronLLM-Attempts` y `X-KronLLM-Dropped-Params`. El costo va en la API nativa y en el historial: en un stream no se conoce al enviar cabeceras.

### Parámetros no admitidos

Descartar un campo en silencio cambia resultados sin avisar; rechazarlo todo impide cambiar de modelo. Se distingue por efecto ([ADR-08](decisiones.md#adr-08)):

| Tipo | Ejemplos | Por defecto |
|---|---|---|
| Cambia el contrato | `tools`, `response_format`, `n`, imágenes, `strict` | 400 `unsupported_capability`, o se excluye el despliegue si hay otro |
| Ajuste de estilo | `temperature`, `top_p`, `seed`, penalizaciones | Se omite y se avisa en `X-KronLLM-Dropped-Params` |

Cada alias puede endurecerlo a «rechazar siempre».

## Modelo canónico

Un mensaje es una lista de bloques: texto, imagen, llamada, resultado, razonamiento, rechazo y opaco ([código](../protocol/model.py), [ADR-06](decisiones.md#adr-06)). Traducir devuelve siempre el resultado **y sus pérdidas**, con un efecto:

| Efecto | Significa | Qué hará el núcleo |
|---|---|---|
| `contract` | No se cumplirá algo que la aplicación pidió | 400, o buscar otro despliegue |
| `context` | El modelo verá menos que antes | Seguir y avisar |
| `style` | Un ajuste se omite o se aproxima | Seguir y avisar |

Ida y vuelta con el **mismo** proveedor: el turno del asistente vuelve igual que llegó, con sus firmas, también si vino por streaming y pasó por una aplicación que solo habla OpenAI ([pruebas](../tests/test_canonical.py)). Lo que se pierde al enviar:

| Se pide | Chat Completions | Anthropic Messages | Gemini `generateContent` |
|---|---|---|---|
| Texto, herramientas, imagen incrustada | Igual | Igual | Igual |
| Imagen por dirección | Igual | Igual | `contract`: solo documenta archivos subidos a Google |
| Imagen en el resultado de una herramienta | `contract` | Igual | Igual |
| Herramienta que falló (`is_error`) | `context` | Igual | Igual |
| Instrucciones a mitad de la conversación | Igual | `contract` si el modelo no las admite | `contract` |
| Una sola llamada a la vez | Igual | Igual | `contract` |
| `strict` en una herramienta | Igual | Igual | `contract` |
| `temperature`, `top_p` | Igual | `style`: retirados en la API `2026-10-21` | Igual |
| `seed` | Igual | `style` | Igual |
| Esfuerzo de razonamiento | Igual | `style` en `minimal` | `style` en `none` y `max` |
| Ver el razonamiento | `style`; algunos compatibles lo enseñan | Resumen | Resumen |
| Razonamiento de **otro** proveedor | `context` | `context` | `context` |
| Límite de salida sin indicar | Igual | Obligatorio: lo pone el catálogo | Igual |

Al recibir, se declaran como `context` las citas de Gemini y las herramientas que ejecuta el proveedor. Hacia Chat Completions no caben una imagen generada ni los finales `paused`, `failed` y `other`: son un error, no un `stop` falso.

**Consumo.** Anthropic no suma la caché a la entrada y Gemini no suma el razonamiento a la salida. En el canónico, los totales incluyen sus partes, como piden las convenciones de OpenTelemetry; lo no informado es desconocido.

**Nombres ajenos.** El campo o el código que escribe un cliente o un proveedor solo se repite en un error o un aviso si son letras y guiones bajos, 40 como mucho; si no, «desconocido». Una clave pegada donde no toca no llega a un registro ([prueba](../tests/test_canonical.py)).

## Proveedores

Un adaptador traduce en los dos sentidos, clasifica errores y declara qué sabe hacer. No conoce organizaciones, claves de API, presupuestos ni la base de datos.

```python
class ProviderAdapter(Protocol):
    protocol: str                                   # "anthropic-messages"
    def operations(self) -> frozenset[Operation]: ...
    def prepare(self, call: CanonicalCall, target: Target) -> UpstreamRequest: ...
    def events(self, stream: ByteStream) -> AsyncIterator[CanonicalEvent]: ...
    def classify(self, failure: UpstreamFailure) -> FailureKind: ...
```

El adaptador **prepara**; quien envía es el núcleo. Así la protección de red, los tiempos y los registros no dependen de cada adaptador.

| Proveedor | Protocolo | Credencial | Etapa |
|---|---|---|---|
| Compatible con OpenAI, genérico | Chat Completions | Bearer o ninguna | 0.1 |
| OpenAI | Chat Completions | Bearer | 0.1 |
| Ollama | Perfil del compatible | Ninguna | 0.1 |
| Anthropic | Messages, nativo | Clave | 0.2 |
| Google Gemini | Nativo | Clave | 0.2 |
| Azure OpenAI | Compatible, con rutas propias | Clave; Entra ID en 1.1 | 0.2 |
| Mistral, DeepSeek, Groq, Hugging Face, vLLM, LM Studio | Perfiles del compatible | Bearer o ninguna | 0.2 |
| Amazon Bedrock | Por decidir en T7-01: compatible o Converse | Clave de Bedrock o SigV4 | 1.1 |
| Vertex AI | Gemini nativo | Cuenta de servicio | 1.1 |
| Cohere | Nativo: chat, embeddings y rerank | Bearer | 1.1 |

Un **perfil** son datos: dirección, cabeceras y diferencias conocidas. Tres formas de añadir un proveedor, de menos a más trabajo:

1. **Desde la consola:** uno compatible con OpenAI, sin código.
2. **Un perfil** en el repositorio: un archivo y su prueba de contrato.
3. **Un adaptador externo:** paquete con el punto de entrada `kronllm.providers`, instalado en una **imagen derivada**. La consola nunca instala código.

## Capacidades

Por **modelo y despliegue**, no por proveedor. Cada dato lleva procedencia:

| Procedencia | Significado |
|---|---|
| `catalog` | Viene con KronLLM, con fuente y fecha |
| `probed` | Se comprobó contra ese despliegue, con fecha |
| `operator` | Lo fijó quien administra. Manda sobre los demás |
| `unknown` | Nadie lo sabe. **No se trata como admitido** |

Cubre operaciones, modalidades de entrada y salida, herramientas, JSON Schema, streaming, ventana de contexto, salida máxima y parámetros aceptados. Comprobar puede costar dinero: la consola lo avisa y nunca es automático.

**Ventana de contexto:** se estima antes de enviar y se rechaza lo que con seguridad no cabe. KronLLM no recorta ni resume mensajes: cambiaría lo que la aplicación pidió.

## Enrutado

```mermaid
flowchart LR
  A[Alias] --> F1[Permitido para la clave]
  F1 --> F2[Dentro de la frontera de datos]
  F2 --> F3[Capaz de lo que se pide]
  F3 --> F4[Sano y con cupo]
  F4 --> E[Estrategia: prioridad, peso, costo, latencia]
  E --> D[Orden de intentos]
```

Los filtros siempre van antes que la estrategia: ningún ahorro justifica un destino no permitido. La decisión y los descartes, con su motivo, quedan en el registro de la petición.

### Qué se reintenta

| Fallo | ¿Mismo despliegue? | ¿Otro despliegue? |
|---|---|---|
| No se llegó a conectar | Sí | Sí |
| 429 momentáneo, 503, 529 | Sí, respetando `retry-after` | Sí |
| 429 por tope de gasto, 401, 403 | No | Sí, y se alerta |
| 500 o 502 recibido | No | Una vez |
| 408 o 504 recibido, tiempo agotado o conexión cortada tras enviar: **pudo cobrarse** | No | Solo si el alias lo permite |
| 400, contenido rechazado | No | No |
| Con contenido ya enviado al cliente | No | No |
| Petición con herramientas que ejecuta el proveedor | Solo si no se llegó a conectar | Igual |

- Dos reintentos como máximo por petición, en total, y siempre dentro del plazo del cliente.
- **Espera:** exponencial y con azar completo: entre cero y `0,5 s × 2ⁿ`, 8 s como mucho. `retry-after` manda sobre ella; si no cabe en el plazo, no se espera: otro despliegue o error. Un 429 no se clasifica solo por su número.
- **Repetir un 502 o un 504 en el mismo sitio, como hacen muchos clientes, puede pagar dos veces.** Por eso no se hace ([ADR-09](decisiones.md#adr-09)).
- Cada intento se registra y se paga por separado.
- **Frontera de datos** ([ADR-10](decisiones.md#adr-10)): cada despliegue es `local` o `external`. De local a externo no se pasa jamás salvo que el alias lo declare.

**Duplicados.** Con `Idempotency-Key`, una repetición mientras la primera sigue en curso recibe 409. Terminada, recibe el resultado si el proyecto guarda contenido y, si no, 409 con el identificador original. La misma clave con otro cuerpo es 422.

### Tiempos límite

Valores de partida, por confirmar en T1-08 y ajustables por despliegue. Un modelo local que carga desde disco necesita más.

| Tiempo | Partida | Si vence |
|---|---|---|
| Conectar | 5 s | Se reintenta: no se envió nada |
| Primer dato | 120 s | Pudo cobrarse |
| Entre datos, contando los de actividad | 60 s | Pudo cobrarse; si ya se envió contenido, error dentro del stream |
| Total | 600 s | Igual |

El total coincide con el que traen los SDK de OpenAI. Un nivel lento, como *flex*, lleva el suyo.

### Cortes

Uno por despliegue. Cuenta por separado dos clases de fallo:

| Clase | Qué cuenta | Etapa |
|---|---|---|
| Disponibilidad | Sin conexión, 5xx, tiempos agotados | T3-05 |
| Calidad | Un 200 vacío, con final `failed` o que incumple el JSON Schema pedido | T3-10 |

- **No cuentan** un rechazo, una abstención, un final por longitud, un 400 ni una cancelación.
- **Una sola clave no abre un corte para las demás:** bastaría un esquema imposible para dejar sin servicio a otra organización. Hacen falta fallos de varias claves; si vienen de una, el corte es solo suyo.
- Un corte **desvía lo siguiente**; no repite lo ya cobrado.

## Costos y presupuestos

Los importes son decimales exactos, nunca coma flotante, y cada uno dice de dónde sale: `reported` (lo dio el proveedor), `calculated` (tokens informados × precio), `estimated` (sin consumo informado) o `unknown` (sin precio). **Desconocido no es cero.** Cada registro guarda la versión del precio usada; cambiar un precio no reescribe el pasado.

1. **Reservar** antes de enviar: entrada estimada más salida máxima, en una sentencia atómica por cada nivel con presupuesto.
2. **Liquidar** al terminar, con el consumo real.
3. Una reserva abandonada caduca y se liquida como `estimated`.

Niveles: organización, proyecto, aplicación, clave y usuario, con periodo diario o mensual en la zona horaria de la organización. Vale el más restrictivo. Un modelo sin precio no puede usarse bajo un presupuesto estricto.

**Usuario** es quien entra en la consola o, en llamadas de una aplicación, el identificador opaco que esta envía. Ese identificador lo afirma la aplicación: sirve para repartir gasto, no para autorizar.

## Dominio

```mermaid
erDiagram
  Organization ||--o{ Project : contiene
  Organization ||--o{ Membership : agrupa
  User ||--o{ Membership : tiene
  Project ||--o{ Application : contiene
  Application ||--o{ ApiKey : usa
  Provider ||--o{ Credential : autentica
  Provider ||--o{ Deployment : ofrece
  Model ||--o{ Deployment : se_sirve_en
  Model ||--o{ Capability : declara
  Model ||--o{ PriceVersion : cuesta
  Alias ||--o{ RouteTarget : apunta
  Deployment ||--o{ RouteTarget : recibe
  Project ||--o{ Alias : define
  ApiKey ||--o{ RequestRecord : origina
  RequestRecord ||--o{ Attempt : intenta
  Budget ||--o{ Reservation : aparta
```

| Entidad | Reglas esenciales |
|---|---|
| **Organization**, **Project** | Existe siempre una de cada por defecto. Toda fila de cliente lleva `organization`, no nula, desde la primera migración. Consultarla sin decir cuál es un error, también en producción ([código](../tenancy/scope.py)) |
| **Application** | Identidad de servicio de un proyecto. No es una persona ni entra en la consola |
| **ApiKey** | `kllm_<prefijo>_<secreto>`. Se enseña una vez; solo se guarda su hash. Alcances, alias permitidos, caducidad y límites. Rotar deja convivir dos durante un plazo |
| **Provider** | De la instancia o de una organización. La dirección la fija un administrador, nunca una petición |
| **Credential** | Cifrada. Se sustituye; no se vuelve a leer |
| **Deployment** | Un modelo en un proveedor con una credencial. Lleva frontera de datos, región y límites |
| **Alias** | Nombre estable que usan las aplicaciones, con revisiones: publicar crea una y volver atrás es elegir otra |
| **RequestRecord**, **Attempt** | Metadatos, consumo, costo y decisión. Nunca secretos; contenido, solo si el proyecto lo activa |
| **PriceVersion** | Inmutable, con vigencia, moneda y origen |

### Permisos

Una sola función decide y deniega por defecto. Los roles se conceden en una organización o en un proyecto.

| Rol | Puede |
|---|---|
| `platform.owner` | Todo en la instancia. Siempre queda uno |
| `platform.auditor` | Leer configuración y auditoría, sin secretos ni contenido |
| `org.admin` | Proyectos, miembros, proveedores y presupuestos de su organización |
| `project.admin` | Aplicaciones, claves y alias de su proyecto |
| `project.member` | Playground y métricas de su proyecto |

## Identidad y KronIAM

| Quién | Cómo entra | Disponible |
|---|---|---|
| Primer propietario | Cuenta local, con código de instalación de un uso o desde la terminal | 0.1 |
| Equipo en la consola | OpenID Connect: KronIAM u otro | 0.4 |
| Aplicación | Clave de API | 0.1 |
| Persona, a través de una aplicación | Token de KronIAM con introspección y audiencia de KronLLM | 1.1 |
| Servicio con `client_credentials` | Token de KronIAM | Cuando KronIAM publique su etapa E6 |

KronLLM funciona completo sin KronIAM. Al integrarse, sigue su [contrato](https://github.com/Blandskron/KronIAM/blob/main/docs/guias/contrato.md): la persona es su `sub`, no su correo; un rol vale solo en la `organization` que lo acompaña; y `platform.owner` se concede en KronLLM, nunca por un rol recibido.

## Integraciones

El contrato es HTTP. Ningún proyecto necesita una biblioteca de BLANDSKRON.

| Consumidor | Cómo | Qué deja de mantener |
|---|---|---|
| KronFlow | Cambiar dirección y clave en su cliente de Groq | Precios y credencial del proveedor |
| KronDocs | Apuntar su opción `openai_compatible` | Cifrado de claves, SSRF y variantes por proveedor |
| KronCode | Su proveedor «Custom» | Nada: sigue siendo local primero |
| KronRAG, KronLearn, Agnara | API compatible; embeddings y, más adelante, rerank | Por revisar |
| Otros lenguajes y frameworks | SDK de OpenAI con `base_url`, o HTTP | Credenciales, reintentos y costos |

**MCP y A2A** quedan fuera del núcleo ([ADR-20](decisiones.md#adr-20)).

## Observabilidad

- **Métricas** Prometheus: latencia, tiempo hasta el primer token, errores por clase, intentos, cortes, tokens, costo y reservas. Etiquetas de baja cardinalidad: nunca clave, usuario ni petición.
- **Trazas** OpenTelemetry: una de la petición y una por intento. Se propaga `traceparent` hacia dentro; hacia un proveedor externo, no. Se exportan por OTLP/protobuf desde una cola acotada: llena, descarta y lo cuenta.
  - **Atributos**, leídos de las [convenciones](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/registry/spans/gen_ai.client.inference.md) el 2026-12-23, aún en *Development*: `gen_ai.operation.name` (`chat`) y `gen_ai.provider.name`, obligatorios; `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.finish_reasons`, `error.type`; y `gen_ai.usage.` con `input_tokens`, `output_tokens`, `cache_read.input_tokens`, `cache_write.input_tokens` y `reasoning.output_tokens`. Un dato desconocido no se envía como cero.
  - **Nunca** `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions` ni `gen_ai.tool.definitions`: llevan contenido.
  - El identificador de petición va en la traza, nunca como etiqueta de una métrica.
- **Registros** JSON, sin cuerpos, cabeceras de autorización ni URL con parámetros.
- **Correlación:** `X-Request-Id` lo genera siempre KronLLM. El `X-Correlation-Id` recibido se valida, se guarda aparte y se devuelve.
- **Salud:** `live` no toca nada externo. `ready` comprueba base, migraciones y clave maestra. La salud de un proveedor nunca hace fallar `ready`: reiniciar no lo arregla.

## Imagen y despliegue

| Entorno | Forma |
|---|---|
| Probar | Un contenedor, un volumen, SQLite. `127.0.0.1:8070` |
| Un servidor | Compose con PostgreSQL y un proxy con TLS |
| Kubernetes y nube | `gateway` con réplicas, `console` y `worker` aparte, PostgreSQL y Valkey gestionados |

La imagen sigue la de KronIAM: multietapa, bases fijadas por digest, usuario sin privilegios, `--read-only`, `amd64` y `arm64` probadas por separado, SBOM y procedencia firmada. Un proxy delante **no debe acumular** la respuesta, o romperá el streaming: la guía lo cubre.

El puerto 8070 evita los que ya usan KronIAM y KronFlow (8000 a 8002, 8080, 8081 y 8090).
