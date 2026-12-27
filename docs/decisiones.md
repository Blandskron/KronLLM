# Decisiones de arquitectura

Por qué KronLLM es como es. Una decisión sin código todavía se puede cambiar: hazlo aquí, con el motivo. **Revisar si** dice qué hecho obligaría a reabrirla. Al final, los [hechos de los proveedores](#hechos-de-los-proveedores) que las condicionan.

## Pendientes del propietario

| ID | Decisión | Hace falta para |
|---|---|---|
| P-01 | Confirmar Apache-2.0 ([ADR-18](#adr-18)) | Aceptar contribuciones |
| P-02 | Logotipos de KronLLM y color de marca; registrarla en KronDesignSystem | Consola, en E2. Mientras, la marca `blandskron` |
| P-03 | Proteger `develop` y `main`, y activar los avisos privados de seguridad en GitHub, hoy desactivados. `develop` ya existe | Cerrar T0-03 |
| P-04 | Cuentas de prueba con tope de gasto en los proveedores | Cerrar T0-06 con respuestas grabadas; pruebas reales de E1 y E2 |
| P-05 | Descripción del [repositorio de Docker Hub](https://hub.docker.com/r/blandskron/kronllm), que pide tu cuenta. La `0.0.0`, sin funciones, se publicó con tu autorización el 2026-12-23, desde `main` y a mano: con SBOM, sin firma | Publicar la 0.1 |

## ADR-01

**Monolito modular en una imagen, con papeles de proceso.**

- **Porque** la promesa es instalar con un contenedor. Los papeles `gateway`, `console` y `worker` dan el aislamiento de una separación en servicios sin su red, sus contratos internos ni sus despliegues.
- **Descartado:** microservicios; una consola en otra imagen.
- **Coste:** en `all`, una consulta pesada de la consola compite con las peticiones. Por eso producción separa papeles.
- **Revisar si** una medición muestra que los planos necesitan lenguajes o ritmos de publicación distintos.

## ADR-02

**Django 5.2 LTS para el plano de control; FastAPI para el de datos.** Se construye así desde la 0.1; la medida T0-05 lo confirma o lo cambia antes de la 1.0. Dejó de frenar la 0.1 el 2026-12-26: el framework solo vive en `gateway`, y esperar dejaba sin servidor a todo lo demás.

| Opción | A favor | En contra |
|---|---|---|
| Solo Django | Un framework, un OpenAPI | Un middleware síncrono ocupa un hilo por stream. El plano de datos arrastra sesiones, CSRF y plantillas que no usa |
| Solo FastAPI | Un framework, asíncrono | Rehacer consola, formularios, migraciones y permisos que KronIAM ya resolvió |
| **Los dos, sobre un solo dominio** | Cada plano usa lo adecuado; el expuesto no contiene rutas de administración | Dos frameworks que actualizar y dos esquemas OpenAPI |

- **Porque** los planos difieren en lo que importa: conexiones largas frente a formularios, claves frente a sesiones, público frente a privado.
- **Límite:** FastAPI solo aparece en `gateway`. `core`, `protocol`, `providers` y `routing` no importan ningún framework, así que cambiarlo afecta a un módulo.
- **Python 3.14**, como KronIAM.
- **Lo sirve `uvicorn`,** en un solo proceso y con `h11`, que ya venía con `httpcore2`. FastAPI y él añaden Starlette, Pydantic y Click. Sin su registro de accesos: copia la dirección entera, y hay quien pone ahí la clave.
- **Revisar si** T0-05 muestra que Django asíncrono, sin middleware, queda a menos de un 20 % de CPU por stream: entonces gana la opción de un solo framework.

## ADR-03

**SQLite para probar, PostgreSQL en producción.** PostgreSQL es obligatorio con más de un proceso que escriba.

- **Porque** elimina el segundo contenedor en la primera prueba, igual que en KronIAM.
- **Coste:** la suite corre en los dos motores. Ninguna regla de seguridad depende de funciones de PostgreSQL.
- **Límite:** SQLite admite una escritura a la vez. El consumo se escribe por lotes; las reservas de presupuesto, no.

## ADR-04

**Redis o Valkey solo con varias réplicas de `gateway`.** Hasta entonces, límites y cortes viven en memoria y los presupuestos en la base.

- **Porque** un solo proceso no necesita compartir nada. Obligar a instalarlo duplica los servicios de quien empieza.
- **Consecuencia:** arrancar una segunda réplica sin él **falla con una explicación**. No se aplican límites multiplicados en silencio.
- **Los presupuestos siempre van a la base:** son dinero y deben sobrevivir a un reinicio.

## ADR-05

**Adaptadores propios sobre `httpcore2`. Ni LiteLLM ni los SDK de los proveedores.**

- **Porque** el adaptador es el producto: decide qué se pierde al traducir. KronCode llegó a lo mismo por tamaño y auditoría. LiteLLM trae 27 dependencias directas y en 2026 sufrió dos versiones maliciosas en PyPI y una [inyección SQL sin autenticar](https://github.com/BerriAI/litellm/security/advisories/GHSA-r75f-5x8p-qvmc).
- **`httpcore2` y no `httpx`,** como decía esta decisión hasta el 2026-12-26. Es la capa de conexiones de [`httpx2`](https://github.com/pydantic/httpx2), la continuación de `httpx` que mantiene Pydantic. Permite comprobar la IP al abrir la conexión por una interfaz pública, y conserva el nombre en la URL: cambiarlo por la IP haría que dos servidores con la misma compartieran una conexión validada para uno solo. Solo la usa [core/net.py](../core/net.py).
- **Coste de bajar un nivel:** las cabeceras y los errores los escribe KronLLM. Arrastra `anyio`, `h11`, `idna` y `truststore`; esta última no se usa.
- **Descartados los SDK:** cada uno trae sus reintentos, tiempos y cliente HTTP, que chocarían con los nuestros y ocultarían intentos cobrados.
- **Coste:** hay que seguir los cambios de cada proveedor. Lo acotan los perfiles, las pruebas de contrato con respuestas grabadas y una ejecución periódica contra las API reales.
- **Excepción:** firmas y tokens (SigV4, cuentas de servicio) usan la biblioteca oficial del proveedor. Criptografía propia, no.
- **Revisar si** mantener un adaptador cuesta más que todos los demás juntos.

## ADR-06

**Modelo canónico propio, por bloques de contenido, con extensiones opacas.** Ni Chat Completions ni Responses son el formato interno.

- **Porque** Chat Completions no expresa razonamiento firmado, citas ni puntos de caché. Con herramientas, Anthropic exige devolver los bloques de razonamiento intactos: perderlos rompe la conversación.
- **Cómo:** mensajes formados por bloques tipados (texto, imagen, audio, llamada, resultado, razonamiento). Lo que solo entiende un proveedor viaja en `extensions["<origen>"]`, sin interpretar, y solo vuelve a ese origen. Cada adaptador toma de ahí una **lista cerrada** de claves: el dato pasa por manos del cliente y no debe colar campos en la petición ([ADR-19](#adr-19)).
- **En la API compatible**, van en un campo adicional del mensaje, `kronllm`, con una huella del texto visible: si la aplicación editó el mensaje, se descartan y se avisa. El SDK de OpenAI para Python lo devuelve intacto ([prueba](../tests/test_contract.py)); los de otros lenguajes, sin probar. Un cliente que no lo devuelva sigue funcionando, sin ese razonamiento.
- **Descartado:** Responses como formato interno: aún es una especificación joven y muchos proveedores solo ofrecen su variante sin estado.
- **Validado en T0-06, en parte:** [tabla de pérdidas](arquitectura.md#modelo-canónico), con ejemplos publicados por los proveedores y los tipos de sus SDK. **Ningún modelo real ha aceptado aún una firma devuelta**: faltan cuentas de prueba (P-04).
- **Cambiar de proveedor a mitad de un turno con herramientas** funciona, pero el modelo nuevo no ve el razonamiento anterior. Gemini exige una firma y se le envía la que Google documenta para historiales ajenos, y que desaconseja salvo necesidad.
- **Por decidir en T2-07:** Google llama *legacy* a `generateContent` y recomienda su Interactions API, que guarda las conversaciones salvo `store: false`. Sus pasos parecen caber en estos bloques; es una lectura, no una prueba.

## ADR-07

**`/v1` compatible con OpenAI para las aplicaciones; `/api/v1` para administrar.**

- **Porque** es lo que ya hablan los SDK, los frameworks y los proyectos Kron: no hay que aprender nada nuevo ni instalar una biblioteca propia.
- **Una clave de aplicación nunca abre `/api/v1`**, aunque su dueño sea administrador.
- **Aplazada** la API nativa, que diría ruta y costo: después de la 1.0, si alguien la pide.

## ADR-08

**Capacidades por modelo, con procedencia, y nada descartado en silencio.** Detalle en [arquitectura](arquitectura.md#capacidades).

- **Porque** los proveedores ignoran campos sin avisar, y dentro de uno mismo unos modelos rechazan lo que otros aceptan.
- **Lo desconocido no se supone:** un modelo local nuevo empieza sin herramientas ni imágenes hasta que se comprueba o alguien lo declara.
- **Descartado:** preguntar al proveedor en cada arranque; copiar el catálogo de otro proyecto sin fecha ni origen.

## ADR-09

**Solo se reintenta lo que con seguridad no se cobró; lo dudoso se declara.** Tabla en [arquitectura](arquitectura.md#qué-se-reintenta).

- **Porque** repetir tras un tiempo agotado puede pagar dos veces la misma respuesta.
- **Un solo sitio reintenta:** el núcleo. Los adaptadores no.
- **Coste:** más errores visibles con proveedores lentos. El alias puede aceptarlo con un ajuste explícito.
- **Un corte se dice dentro del stream.** El SDK de OpenAI da por buena una respuesta que termina sin `finish_reason` ([prueba](../tests/test_contract.py)): cerrar la conexión sin más escondería el fallo.

## ADR-10

**Un modelo local nunca pasa a uno externo sin decirlo.**

- **Porque** quien elige un modelo local suele hacerlo para que sus datos no salgan. KronCode ya lo prohíbe por contrato.
- **Cómo:** `local` o `external` es un dato obligatorio del despliegue. Un alias que mezcle los dos exige activar «puede salir», y la consola lo muestra siempre.
- `local` lo declara quien administra: KronLLM no puede saber qué hay detrás de una dirección privada.

## ADR-11

**Presupuestos con reserva previa y costo con procedencia.** Detalle en [arquitectura](arquitectura.md#costos-y-presupuestos).

- **Porque** comprobar el gasto después deja que cien peticiones simultáneas lo superen todas.
- **Coste:** una escritura por petición con presupuesto, y reservas mayores que el gasto final. Sin `max_tokens` se reserva el máximo configurado del alias.
- **Límite declarado:** es un control, no una factura. La factura es la del proveedor.

## ADR-12

**Los prompts y las respuestas no se guardan salvo que un proyecto lo active.**

- **Porque** es el dato más sensible y casi nadie lo necesita para operar.
- **Al activarlo:** plazo de retención obligatorio, cifrado, permiso propio para leerlo y auditoría de cada lectura. Nunca en registros ni trazas.
- **Consecuencia:** sin él no hay repetición de respuestas ni datasets a partir de tráfico real.

## ADR-13

**Credenciales cifradas con AES-256-GCM y clave maestra fuera de la base; claves de API solo como hash.**

- **Cifrado** con `cryptography`, clave por propósito derivada con HKDF y contexto autenticado: tabla, fila, campo y organización. Un cifrado copiado a otra fila no se abre. En una credencial, el campo es la dirección del proveedor: cambiarla en la base tampoco sirve para enviarla a otro servidor.
- **Claves de API:** SHA-256. Basta porque las genera KronLLM con al menos 256 bits aleatorios; un hash lento añadiría latencia sin proteger más.
- **La clave maestra** nace en el volumen, al instalar, o se monta como secreto. Nunca se crea otra al no encontrarla. Se puede rotar. Sin ella, una copia de la base no revela credenciales y **tampoco se recupera**: la guía de copia lo dice primero.
- **Gestores externos** (Vault y los de cada nube): después de la 1.0, tras la misma interfaz.

## ADR-14

**Organización y proyecto por defecto desde la primera migración**, con clave no nula.

- **Porque** añadir el aislamiento después reescribe todas las tablas y deja consultas sin filtrar.
- La consola no los enseña mientras solo exista uno de cada.
- **Descartado:** una base o un esquema por cliente.

## ADR-15

**Una cuenta local para arrancar; OpenID Connect para los equipos.** KronIAM es la opción recomendada, no un requisito.

- **Porque** segundo factor, passkeys, invitaciones y recuperación ya están en KronIAM. Repetirlos aquí crearía un segundo sistema de identidad.
- **Consecuencia:** sin OIDC no hay segundo factor. La consola lo advierte y la guía de producción exige OIDC o red privada.
- **El propietario local permanece** como acceso de emergencia si cae el proveedor de identidad.
- **La contraseña se guarda con scrypt**, el de Django: N=2¹⁴, r=8, p=5, una de las opciones de [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html), leída el 2026-12-23. Argon2id es su primera elección, pero añade una dependencia para proteger una sola cuenta. Si se cambia, Django recalcula la huella al entrar.
- **Se usa `django.contrib.auth`** para sesión y contraseñas. Trae tablas de permisos y grupos que quedan vacías de uso: aquí los permisos los decide `access`.
- **Descartado:** depender de KronIAM para arrancar; importar su código como biblioteca.

## ADR-16

**Tareas en la base, con un papel `worker`. Sin Celery.**

- **Porque** lo periódico (retención, caducidad de reservas, sondas, alertas) es poco y tolera segundos. LiteLLM documenta el problema contrario: cada proceso registraba sus propias tareas.
- **Cómo:** una fila con arrendamiento elige un solo `worker` activo. Los trabajos se toman con bloqueo de fila y son idempotentes.
- **Revisar si** los trabajos por lotes, después de la 1.0, superan lo que PostgreSQL maneja con holgura, medido.

## ADR-17

**KronDesignSystem como copia local detrás de piezas propias**, igual que KronIAM: versión exacta con hash, sin CDN, Node ni npm en la imagen.

- **Coste:** es una versión alfa y no tiene gráficas. Las de la consola serán SVG generado en el servidor, con tabla equivalente.
- **Sin SPA.** El playground necesita JavaScript para el streaming; el resto de la consola funciona sin él.

## ADR-18

**Apache-2.0, con la marca fuera de la licencia.** Por confirmar (P-01).

- **Porque** es la de KronIAM, KronFlow y Agnara, y concede patentes de forma expresa, útil en infraestructura que otros integran. KronDocs, KronPlan y KronDesignSystem usan MIT, compatible.
- **Sin funciones de pago** escondidas en el código: seguridad, permisos y auditoría no se reservan.

## ADR-19

**La petición no elige destino, credencial ni política. No hay passthrough genérico.**

- **Porque** es el patrón que más se repite en los [avisos de LiteLLM](https://github.com/BerriAI/litellm/security/advisories): una URL, una credencial o un ajuste interno aceptados en el cuerpo.
- **Consecuencia:** un campo desconocido en `/v1` se rechaza o se ignora con aviso; nunca llega a configuración interna.
- **Coste:** una función nueva de un proveedor no se puede usar hasta que su adaptador la admita.

## ADR-24

**Se instala sin pantalla: un archivo y la terminal. La consola viene después.**

- **Porque** quien integra KronLLM suele ser un agente, y un asistente en el navegador lo deja parado. Una persona también gana: el archivo se revisa y se guarda con el proyecto.
- **Cómo:** `kronllm.toml` declara proveedores y alias; `kronllm apply` lo aplica, y repetirlo no cambia nada. `kronllm keys create` escribe la clave, y solo la clave, para guardarla sin enseñarla.
- **El archivo nunca contiene una credencial,** solo la ruta donde está. Así puede ir al repositorio.
- **Quién puede:** quien ejecuta órdenes en el servidor, como en `create-owner`. No hace falta propietario hasta que exista la consola.
- **Sin propietario también hay algo que perder:** `migrate` no repone una clave maestra perdida si ya hay credenciales ([prueba](../tests/test_catalog.py)).
- **TOML** porque lo lee la biblioteca estándar de Python; YAML añadiría una dependencia.
- **Coste:** hay dos formas de cambiar lo mismo. Usan los mismos servicios, y la consola enseñará qué viene del archivo.
- **Decidido** el 2026-12-26. Antes, la 0.1 exigía la consola.

## Para después de la 1.0

Acordado, sin detallar. Las decisiones 20 a 23 estaban aquí; su texto completo está en la historia de Git.

- **MCP y A2A,** opcionales y separados. KronLLM no ejecuta herramientas ni coordina agentes.
- **Mínimos de la organización:** un proyecto, un alias o una clave solo los endurecen. Un guardrail que falla o tarda, bloquea.
- **Citas:** KronLLM puede comprobar que existen; no busca documentos ni corrige la respuesta en silencio.
- **Caché del proveedor:** KronLLM no reordena el prompt para aprovecharla. El orden cambia lo que el modelo responde.

## Hechos de los proveedores

Leídos en su documentación el 2026-12-23, salvo que se diga otra fecha. Compruébalos otra vez antes de programar contra ellos.

| Hecho | Consecuencia | Fuente |
|---|---|---|
| Anthropic declara que su capa compatible con OpenAI es para probar, no para producción. Ignora `reasoning_effort`, `seed` y `strict` | Adaptador nativo | [compatibilidad](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk) |
| Su API `2026-10-21` retira `temperature`, `top_p` y `top_k`: enviarlos es un 400 | El adaptador declara la pérdida | [versiones](https://platform.claude.com/docs/en/api/versioning) |
| Con herramientas, el razonamiento debe volver exactamente como llegó | Bloques opacos en el canónico | [errores](https://platform.claude.com/docs/en/api/errors) |
| Ese razonamiento está ligado a la cuenta y a lo que lo precede | Una conversación conserva su destino; nada reescribe el historial | [razonamiento conservado](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking) |
| Mientras razona en silencio llegan eventos sin texto; descartarlos provoca tiempos agotados | Se reenvían como actividad | [bloques](https://platform.claude.com/docs/en/build-with-claude/thinking/reference/blocks) |
| Un 429 puede ser momentáneo o un tope de gasto. Un stream puede fallar después de un 200 | Se clasifica el error, no su número | [errores](https://platform.claude.com/docs/en/api/errors) |
| Gemini 3 y 4 dan 400 si falta la firma de una llamada del turno en curso. Google llama *legacy* a `generateContent` | Firmas en su bloque exacto; protocolo por decidir en T2-07 | [firmas](https://ai.google.dev/gemini-api/docs/thought-signatures?generate-content=true), [índice](https://aistudio.google.com/llms.txt) |
| DeepSeek devuelve el razonamiento en `reasoning_content`; vLLM lo renombró a `reasoning` | El nombre del campo es un dato del perfil | [DeepSeek](https://api-docs.deepseek.com/guides/thinking_mode), [vLLM](https://github.com/vllm-project/vllm/blob/main/docs/features/reasoning_outputs.md) |
| La caché es automática en OpenAI y Gemini; en Anthropic hay que pedirla, y escribirla cuesta más que no usarla | Apagada por defecto donde hay que pedirla. El precio distingue lectura y escritura | [OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching), [Gemini](https://ai.google.dev/gemini-api/docs/caching), [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Ollama ofrece un subconjunto de la API de OpenAI | Primer proveedor: se prueba sin cuenta ni gasto | [compatibilidad](https://docs.ollama.com/api/openai-compatibility) |
| Ollama ignora `tool_choice`, `parallel_tool_calls`, `strict` y las imágenes por dirección, sin avisar (2026-12-27) | Se declara antes de enviar | [campos que lee](https://github.com/ollama/ollama/blob/main/openai/openai.go) |
| En OpenAI, un 429 con `credit_balance_exhausted` o `…_spend_limit_exceeded` no se arregla esperando (2026-12-27) | Se clasifica aparte de un 429 momentáneo | [errores](https://platform.openai.com/docs/guides/error-codes) |
