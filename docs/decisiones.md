# Decisiones de arquitectura

Todas están en estado `PROPUESTA` hasta que su código exista, y son reversibles hasta entonces. **Revisar si** dice qué hecho obligaría a reabrirlas. Para apartarte de una, cámbiala aquí con el motivo.

## Pendientes del propietario

En E0, P-03 impide cerrar T0-03 y P-04, cerrar T0-06.

| ID | Decisión | Hace falta para |
|---|---|---|
| P-01 | Confirmar Apache-2.0 ([ADR-18](#adr-18)) | Aceptar contribuciones |
| P-02 | Logotipos de KronLLM y color de marca; registrarla en KronDesignSystem | Consola, en E1. Mientras, la marca `blandskron` |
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

**Django 5.2 LTS para el plano de control; FastAPI para el de datos.** Pendiente de confirmar con el spike T0-05.

| Opción | A favor | En contra |
|---|---|---|
| Solo Django | Un framework, un OpenAPI | Un middleware síncrono ocupa un hilo por stream. El plano de datos arrastra sesiones, CSRF y plantillas que no usa |
| Solo FastAPI | Un framework, asíncrono | Rehacer consola, formularios, migraciones y permisos que KronIAM ya resolvió |
| **Los dos, sobre un solo dominio** | Cada plano usa lo adecuado; el expuesto no contiene rutas de administración | Dos frameworks que actualizar y dos esquemas OpenAPI |

- **Porque** los planos difieren en lo que importa: conexiones largas frente a formularios, claves frente a sesiones, público frente a privado.
- **Límite:** FastAPI solo aparece en `gateway`. `core`, `protocol`, `providers` y `routing` no importan ningún framework, así que cambiarlo afecta a un módulo.
- **Python 3.14**, como KronIAM.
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

**Adaptadores propios sobre `httpx`. Ni LiteLLM ni los SDK de los proveedores.**

- **Porque** el adaptador es el producto: decide qué se pierde al traducir. KronCode llegó a lo mismo por tamaño y auditoría. LiteLLM trae 27 dependencias directas y su historial de 2026 está en [investigación](investigacion.md#el-caso-litellm).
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
- **Por decidir en T2-06:** Google llama *legacy* a `generateContent` y recomienda su Interactions API, que guarda las conversaciones salvo `store: false`. Sus pasos parecen caber en estos bloques; es una lectura, no una prueba.

## ADR-07

**Tres superficies: `/v1` compatible, `/kron/v1` nativa y `/api/v1` de administración.**

- **Porque** la compatible no puede crecer sin dejar de serlo. La nativa expresa requisitos, ruta y costo sin campos escondidos.
- **Orden:** la compatible llega en 0.1. La nativa se publica experimental en 0.3 y se congela en 1.0.
- **Una clave de aplicación nunca abre `/api/v1`**, aunque su dueño sea administrador.
- **Descartado:** una API nativa distinta por lenguaje; un SDK propio obligatorio.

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
- **Costo por respuesta aprobada** ([T8-08](../ROADMAP.md#e8-prompts-y-evaluaciones)): el precio por token no dice qué modelo sale más barato si el barato falla más. Necesita evaluaciones; hasta entonces, la estrategia por costo compara solo precios y lo dice.

## ADR-12

**Los prompts y las respuestas no se guardan salvo que un proyecto lo active.**

- **Porque** es el dato más sensible y casi nadie lo necesita para operar.
- **Al activarlo:** plazo de retención obligatorio, cifrado, permiso propio para leerlo y auditoría de cada lectura. Nunca en registros ni trazas.
- **Consecuencia:** sin él no hay repetición de respuestas ni datasets a partir de tráfico real.

## ADR-13

**Credenciales cifradas con AES-256-GCM y clave maestra fuera de la base; claves de API solo como hash.**

- **Cifrado** con `cryptography`, clave por propósito derivada con HKDF y contexto autenticado: tabla, fila, campo y organización. Un cifrado copiado a otra fila no se abre.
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
- **Revisar si** los lotes de la 1.4 superan lo que PostgreSQL maneja con holgura, medido.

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

- **Porque** es el patrón que más se repite en los [avisos ajenos](seguridad.md#lecciones-de-avisos-ajenos): una URL, una credencial o un ajuste interno aceptados en el cuerpo.
- **Consecuencia:** un campo desconocido en `/v1` se rechaza o se ignora con aviso; nunca llega a configuración interna.
- **Coste:** una función nueva de un proveedor no se puede usar hasta que su adaptador la admita. Las conocidas pero no normalizadas se piden en la API nativa, en una lista cerrada por proveedor.

## ADR-20

**MCP y A2A como adaptadores opcionales y separados.**

- **Porque** KronLLM no ejecuta herramientas ni coordina agentes. En el núcleo, serían su mayor superficie de ataque.
- **Qué encaja:** un servidor MCP de solo lectura que consulte modelos, consumo y estado; y, como experimento, un proxy de servidores MCP registrados, con permisos por clave.
- **A2A:** nada que ofrecer mientras KronLLM no sea un agente. Los agentes que hablen A2A lo usan como cualquier aplicación.
- **Revisar si** dos consumidores reales piden gobernar herramientas desde el mismo sitio que los modelos.

## ADR-21

**Un suelo de la organización que nadie por debajo rebaja, y plantillas encima.**

- **Porque** «vale el más restrictivo» no basta si cada proyecto decide qué restringe: falta quien fije el mínimo.
- **Cómo:** el suelo es obligatorio para toda la organización. Proyecto, alias y clave solo **endurecen**: listas permitidas que se cruzan, topes que se quedan con el menor, reglas que se suman. La petición no opina ([ADR-19](#adr-19)).
- **Si un guardrail falla o tarda de más, se bloquea.** Dejar pasar se declara regla a regla; en el suelo, solo quien administra la organización. Cada vez se cuenta en una métrica y consta en el registro.
- **Los filtros del proveedor no cuentan como control:** cambian sin avisar y un modelo local puede no tener ninguno.
- **Coste:** un servicio de detección caído detiene las peticiones que lo exigen. Es lo que significa exigirlo.
- **Sigue siendo una capa más, no una garantía.** Permisos, presupuesto y frontera de datos no dependen de ella.
- **Cuándo:** el suelo de modelos, topes y frontera llega en la 0.4; los guardrails, lo primero después de la 1.0. Lo decidió el propietario el 2026-12-23: adelantarlos sumaba 55 puntos antes de tener una versión estable.

## ADR-22

**KronLLM comprueba una respuesta; no busca documentos ni la reescribe.**

- **Porque** que una cita exista se comprueba con código, sin otro modelo, y sirve a cualquier aplicación. Buscar los documentos es RAG, y queda fuera del [alcance](arquitectura.md#alcance).
- **Cómo:** solo en la API nativa y si se pide. La aplicación envía sus documentos con identificador; la respuesta sigue un esquema plano (`is_answerable`, `answer`, `cited_doc_ids`). `/v1` no cambia: un campo añadido ahí rompería la compatibilidad.
- **Dos niveles que no se confunden.** Que la cita existe es un hecho. Que respalda lo dicho es una estimación de otro modelo: cuesta dinero, se equivoca y se publica con sus errores.
- **Abstenerse es una respuesta válida,** no un fallo: no abre un corte ni se reintenta.
- **Descartado:** imponerlo a toda petición; corregir la respuesta en silencio.

## ADR-23

**KronLLM no reordena el prompt para aprovechar la caché del proveedor.**

- **Porque** el orden cambia lo que el modelo responde, y el razonamiento firmado de Anthropic está ligado a lo que lo precede ([hechos](investigacion.md#hechos-que-condicionan-el-diseño)). Lo estable primero y lo variable al final es trabajo de la aplicación, o de una plantilla de [E8](../ROADMAP.md#e8-prompts-y-evaluaciones).
- **Lo que sí hace:** conserva el orden recibido, mantiene cada conversación en su despliegue, pide la caché donde el proveedor lo exige y enseña cuánto se leyó, cuánto se escribió y si compensó.
- **Apagada por defecto donde hay que pedirla:** escribir cuesta más que no usarla (1,25 veces en Anthropic, o 2 durante una hora). Con prefijos que no se repiten, pierde dinero.
- **Un descuento no es un ahorro:** el 90 o 95 % se aplica a los tokens **leídos** de caché, a partir de un tamaño mínimo; no a la factura.
