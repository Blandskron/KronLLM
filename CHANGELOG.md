# Registro de cambios

Versiones `MAYOR.MENOR.PARCHE`. Hasta la 1.0, una versión menor puede romper el contrato; se dirá aquí.

## 0.1.0 (pendiente de publicar)

La primera versión útil. La fecha se pone el día que se publique la imagen.

- API de administración en `/api/v1`: proveedores, alias, claves y consumo de cada organización que se ve, y la auditoría con filtros, páginas y exportación en CSV o JSONL. Se entra con un token de una persona, que se crea en la nueva página API de la consola, caduca y puede lo que pueda su cuenta en cada petición. Una clave de aplicación no sirve.
- Publicación: la CI guarda la imagen probada de cada arquitectura con su SBOM, y dos flujos que solo lanza a mano el propietario la publican en Docker Hub o GitHub Packages con la procedencia firmada, y ponen la ficha de Docker Hub.
- Consola en `/` del mismo puerto: crear al propietario con el código, entrar, y dar de alta proveedores, alias y claves, y ver el consumo, sin terminal. Con KronDesignSystem 0.2.1, claro u oscuro según el equipo, y sin JavaScript. `kronllm serve --role console` la sirve sola.
- Réplicas: con `KRONLLM_VALKEY_URL`, varias réplicas de `kronllm serve` comparten en Valkey o Redis el ritmo, la concurrencia y los cortes. Sin él, una segunda réplica con la misma base no arranca y dice por qué. Si Valkey no responde, lo que tiene ritmo da 503 `unavailable`. Dependencia nueva: `redis`.
- Trazas con OpenTelemetry: con `KRONLLM_OTLP_ENDPOINT`, cada petición es un tramo enviado al colector en OTLP/HTTP, hijo del `traceparent` de la aplicación, con sus intentos como eventos y sin contenido. Un colector caído no frena nada. Dependencias nuevas: `opentelemetry-api` y `opentelemetry-sdk`.
- Métricas para Prometheus en `/metrics`: peticiones, intentos, tokens, duración, primer token y consumo pendiente, con etiquetas acotadas y sin contenido. Solo existen con `KRONLLM_METRICS_TOKEN_FILE`, y piden ese token como `Bearer`.
- Catálogo de modelos: KronLLM sabe, sin declararlo, el contexto, la salida máxima y lo que admiten los modelos más usados de Anthropic, OpenAI, DeepSeek y Mistral, leídos en la documentación de cada proveedor el 2026-12-30. `/v1/models` los enseña con `source: "catalog"`, la página y la fecha. Lo que declara `kronllm.toml` sigue mandando.
- Retención: el worker borra cada hora el registro de las peticiones de más de 90 días (`KRONLLM_KEEP_REQUESTS_DAYS` lo cambia), los avisos ya enviados, y las sesiones y contadores caducados. La auditoría no se borra.
- Procesos separados: `kronllm serve --role gateway` solo atiende `/v1`, y `--role worker` solo hace los trabajos de la instancia. Una fila con arrendamiento deja un solo worker activo. Sin `--role`, todo en uno, como antes. Hay que ejecutar `kronllm migrate`.
- Mínimos de la organización: `kronllm policy set` limita los destinos (`--model`), exige proveedores locales (`--local`) o pone un tope de salida (`--max-output`). Un proyecto solo puede endurecerlos. Hay que ejecutar `kronllm migrate`.
- Avisos de consumo: `kronllm webhook set https://…` y `budgets set … --alert 80`. Al llegar a un umbral, un POST firmado con HMAC-SHA256, una vez por umbral y mes, con reintentos. Hay que ejecutar `kronllm migrate`.
- Presupuestos mensuales con reserva previa: `kronllm budgets set 50 USD`, también por proyecto (`--project`) o por clave (`--key`). Antes de enviar se aparta el mayor costo posible; si no cabe, 429 `budget_exceeded`. Al guardar la petición se liquida el costo real. Hay que ejecutar `kronllm migrate`.
- Varias organizaciones y proyectos: `kronllm orgs create`, `kronllm projects create`, `--org` antes de cualquier orden, `keys create --project` y `usage --by project`. Una prueba de cruce comprueba que ninguna ruta ni listado enseña lo de otra organización.
- Precios con versión: `[[prices]]` en `kronllm.toml`, con origen y fecha, y `kronllm prices` para verlos. Cada petición guarda el precio que valía y su costo; `kronllm usage` suma el costo por moneda y cuenta las peticiones sin precio, que no se dan por gratis. Hay que ejecutar `kronllm migrate`.
- Roles y permisos: `admin`, `developer` y `viewer` por organización, con una sola decisión que deniega por defecto. `kronllm members list`, `grant` y `revoke`; nadie concede lo que no tiene. Hay que ejecutar `kronllm migrate`.
- Peticiones repetidas: con la cabecera `Idempotency-Key`, de varias iguales solo una llega al proveedor y las demás reciben su respuesta, con `idempotent-replayed: true`. La misma cabecera con otro cuerpo es 422 `idempotency_key_reused`.
- Ritmo y concurrencia: `kronllm keys create --per-minute N --at-once N` limita una clave, y `per_minute` y `at_once` limitan un destino de un alias en `kronllm.toml`. Pasarse da 429 `rate_limited` con `retry-after`; un destino al límite cede el paso al siguiente. Hay que ejecutar `kronllm migrate`.
- Cortes por destino: tras 5 fallos seguidos (sin conexión, 5xx, tiempos agotados, o respuestas vacías o sin el JSON pedido), KronLLM deja de enviarle 30 segundos y usa el siguiente destino del alias. Si los fallos vienen de una sola clave, el corte es solo para ella. Si no queda ningún destino, 503 `provider_paused` con `retry-after`.
- Reintentos y fallback: lo que con seguridad no se cobró se repite o pasa al siguiente destino del alias, dos veces como mucho y dentro del plazo de la petición, con espera exponencial o la que pide `retry-after`. Lo que pudo cobrarse solo pasa a otro destino con `retry_uncertain = true`. Si KronLLM ya repitió, responde con `x-should-retry: false`, y un 503 ya no lo repite además el SDK. Cada petición cuenta sus intentos (`attempts` en `kronllm usage --each`). Hay que ejecutar `kronllm migrate`.
- Un alias puede llevar a varios destinos, con `destinations` en `kronllm.toml`: el de menor `priority` primero y, entre iguales, según `weight`. Se usa el primero que la clave puede usar y que puede cumplir lo pedido. Mezclar destinos locales y externos exige `allow_external = true`. Cada cambio publica una revisión: `kronllm alias revisions` las enseña y `kronllm alias use` vuelve a una. Las capacidades se declaran ahora en cada destino. Hay que ejecutar `kronllm migrate`; los alias de antes pasan a su revisión 1 sin cambiar adónde llevan.
- El manual trae ejemplos en Java, Go y con LangChain, y la CI los ejecuta contra KronLLM con el SDK oficial de cada uno, como los de Python y JavaScript.
- Cada alias puede declarar en `kronllm.toml` qué admite su modelo: `tools`, `images`, `json_schema` y `temperature` (`true` o `false`), y `context_window` y `max_output_tokens`. Lo declarado como no admitido no llega al proveedor: herramientas, imágenes y esquema dan 400 `unsupported_capability`, y `temperature` y `top_p` se omiten y se avisa. Lo que con seguridad no cabe da 400 `context_length_exceeded`. `/v1/models` enseña cada dato con su origen. Hay que ejecutar `kronllm migrate`.
- Seis tipos de proveedor más en `kronllm.toml`: `azure-openai`, `mistral`, `deepseek`, `huggingface`, `vllm` y `lmstudio`, cada uno con los nombres de campo que documenta, probados con un servidor simulado. A DeepSeek, un esquema para la respuesta se rechaza antes de enviarlo, porque solo admite `json_object`.
- Gemini nativo (`kind = "gemini"`): chat, streaming SSE, firmas, herramientas, JSON, lista de modelos y embeddings por lotes con dimensiones. API v1beta sin estado, clave en cabecera protegida, pruebas HTTP simuladas; llamadas reales pendientes de P-04.
- Anthropic como tipo de proveedor, `kind = "anthropic"`, con su API Messages: chat, herramientas, razonamiento con su firma, streaming y caché contada, probado con un servidor simulado y sus ejemplos publicados. Sin embeddings.
- Frontera de datos: cada proveedor es `local` o `external` (`boundary` en `kronllm.toml`; sin decirlo, `external`), y `kronllm keys create --local` hace una clave que no llega a un proveedor externo por ningún alias, ni lo ve en `/v1/models`. Hay que ejecutar `kronllm migrate`.
- Cada fallo de una orden escribe `kronllm: [código] mensaje`, con un código estable que el [manual](docs/integrar.md#errores-de-las-órdenes) explica. Es incompatible para quien leyera el mensaje justo después de `kronllm: `.
- El manual tiene también un ejemplo en JavaScript, y la CI ejecuta los dos, el de Python y el de JavaScript, con los SDK oficiales.
- `kronllm guide` escribe el manual de integración, y `kronllm guide --compose` su `compose.yaml` con la imagen de esa versión, sin el repositorio ni configuración. Van dentro del paquete, copiados al construirlo.
- La CI ejecuta tal cual cada orden del paso 1 del [manual](docs/integrar.md), Compose y copia incluidos, y su ejemplo en Python con el SDK de OpenAI. Las órdenes del manual son ahora concretas: la clave va a `kronllm/clave`, y las copias, a `copias/` y `claves/`, que Git ignora.
- `compose.yaml`: un servicio y un volumen, en `127.0.0.1:8070`. `docker compose up -d --wait` lo deja listo desde un volumen vacío, con Ollama del propio equipo autorizado. Comprobado en Linux; Windows y macOS pendientes. Prueba voluntaria con Ollama local y medida de arranque en el manual.
- `kronllm serve --migrate` prepara la base antes de atender, y `kronllm health` dice si el servidor de ese mismo equipo está listo.
- La imagen trae la carpeta de datos, `/data`, solo para su usuario.
- [Manual de integración](docs/integrar.md) para agentes y personas. Explica cómo ponerlo en marcha desde el repositorio y conectarle un proyecto.
- `kronllm serve`: `/v1/models`, chat y embeddings como la API de OpenAI, con streaming, límites de tamaño y de tiempo, y errores con código propio. La imagen publicada todavía no lo trae.
- Configuración por entorno, clave maestra y cifrado de lo guardado.
- Salida de red protegida y `KRONLLM_PRIVATE_PROVIDERS`, para autorizar modelos en la red propia.
- `kronllm apply` crea o cambia los proveedores y alias que dice `kronllm.toml`, todo o nada. Repetirlo no cambia nada, y el archivo señala dónde está cada credencial, sin contenerla.
- `kronllm doctor` dice qué falla y cómo arreglarlo; con `--json`, para un programa.
- Proveedores, credenciales cifradas y alias, con prueba de conexión.
- Claves de API con `kronllm keys create`, `list` y `revoke`: limitadas a unos alias, con caducidad y revocables.
- Envío de chat, herramientas y embeddings a OpenAI, Groq, Ollama y compatibles, con y sin streaming, probado con un servidor simulado. Lo que un proveedor ignoraría se rechaza antes de enviarlo.
- Respuestas en JSON con `response_format`, como `json_object` o `json_schema`. Si el modelo no lo admite, 400 `unsupported_capability` que lo dice.
- `kronllm serve` escribe en su salida estándar una línea JSON por petición, sin contenido, claves ni direcciones. Cada respuesta lleva su `X-Request-Id`, y se devuelve el `X-Correlation-Id` recibido si es un UUID o una traza.
- `/health/live` y `/health/ready`, sin clave: si el proceso responde, y si la base, sus migraciones y la clave maestra están listas.
- `kronllm audit` enseña cada cambio de proveedores, credenciales, alias, claves, propietario y clave maestra. Solo se añade. Lo anterior a esta versión no consta.
- `kronllm usage` suma peticiones, tokens y tiempo por alias, clave o proveedor; con `--each`, enseña cada petición. Lo que el proveedor no informa consta como desconocido, no como cero. Si la base no responde, el consumo espera en memoria; con 10 000 peticiones pendientes, se rechazan las nuevas con 503.
- `kronllm rotate-master-key` cambia la clave maestra y vuelve a cifrar las credenciales.
- `kronllm backup` copia la base SQLite, también con `serve` en marcha, sin la clave maestra. `kronllm restore` la pone en una carpeta de datos vacía con su clave, y antes comprueba que esa clave abre cada credencial; si algo falla, no deja nada.
- Base de datos en SQLite o PostgreSQL, con una organización y un proyecto por defecto.
- Órdenes `kronllm migrate`, `setup-code`, `create-owner` y `recover-owner`: preparar la instancia, crear a su propietario una sola vez y recuperar su acceso. Sesión con límite de intentos, aún sin pantalla.
- Una petición de chat con dos topes de salida distintos, un tope de cero, `temperature` o `top_p` fuera de rango, u opciones de streaming desconocidas se rechaza en vez de aceptarse.

## 0.0.0 - 2026-12-23

Imagen de muestra en Docker Hub, `amd64` y `arm64`, publicada a mano, con SBOM y sin firma: solo responde a `--version` y `--help`.

- Investigación de plataformas, arquitectura, decisiones, modelo de amenazas y roadmap.
- Herramientas de desarrollo, reglas entre módulos, CI e imagen de prueba. Ninguna función todavía.
- Modelo canónico y su traducción a Chat Completions, Anthropic Messages y Gemini. Aún no envía peticiones.
