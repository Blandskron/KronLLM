# Arquitectura

Cómo se organiza KronLLM por dentro y, al final, por qué: las [decisiones](#decisiones) y los [hechos de los proveedores](#hechos-de-los-proveedores) que las condicionan. **Ya tienen código y pruebas** las reglas entre [módulos](#módulos), el [modelo canónico](#modelo-canónico), la [clave maestra](#clave-maestra), la [salida de red](#salida-de-red), el [primer arranque](#primer-arranque-y-sesión), el [alta de proveedores](#alta-de-un-proveedor), las [claves de API](#claves-de-api), el [envío](#proveedores) a los compatibles con OpenAI, el [servidor](#una-petición) y, de la [observabilidad](#observabilidad), registros, sondas, auditoría, consumo, métricas y trazas. Lo demás es diseño; su orden está en el [roadmap](../ROADMAP.md).

KronLLM **transporta** las llamadas a herramientas; nunca las ejecuta. Agentes, RAG y lógica de negocio quedan fuera.

## Forma general

**Monolito modular: un repositorio, una imagen y una base de datos** ([ADR-01](#adr-01)). El plano de datos atiende a las aplicaciones; el de control, a quien administra.

```mermaid
flowchart LR
  A[Aplicaciones y agentes] -->|"clave de API"| G
  H[Administradores] -->|"sesión"| C
  subgraph K[Contenedor KronLLM]
    G["Plano de datos<br/>FastAPI: /v1"]
    C["Plano de control<br/>Django: consola, /api/v1"]
    W["Tareas de fondo"]
    S["Servicios de dominio"]
    G --> S
    C --> S
    W --> S
  end
  S --> DB[(SQLite o PostgreSQL)]
  S --> V[/Volumen: clave maestra/]
  G --> P1[Proveedores externos]
  G --> P2[Modelos locales]
```

`kronllm serve --role` separa los papeles en procesos distintos, con la misma imagen ([pruebas](../tests/test_workers.py)). Sin decirlo, `all`: todo en uno.

| Papel | Hace |
|---|---|
| `all` | Atiende `/v1` y la consola, y hace los trabajos de la instancia |
| `gateway` | Solo atiende `/v1`. Se pueden poner varios |
| `console` | Solo la [consola](#consola), con sus sondas |
| `worker` | Solo los trabajos de la instancia, hoy los avisos de consumo. No abre puerto |

- **Un solo `worker` activo** ([código](../tenancy/lease.py)): una fila con arrendamiento de 30 segundos. Quien la tiene la renueva en cada vuelta; si se cae, otro la toma cuando caduca, y al parar la deja. Con varios `all`, también trabaja uno solo.
- **Plano de datos y consola, en un solo puerto:** `/v1`, `/health` y `/metrics` van a FastAPI; lo demás, a Django ([código](../config/server.py)).

### Módulos

Cada uno es una carpeta en la raíz, como en KronIAM. Las dependencias van en un solo sentido. [Una prueba](../tests/test_architecture.py) lo comprueba y compara además esta tabla con sus reglas.

| Módulo | Responsabilidad | Puede depender de |
|---|---|---|
| `core` | Configuración, cifrado, salida de red protegida, reloj, errores. Puro: sin Django, FastAPI ni base de datos | — |
| `protocol` | Modelo canónico y sus errores. Puro, y además sin red | — |
| `audit` | Eventos de administración | `core` |
| `tenancy` | Organización, proyecto, aplicación, membresía | `core`, `audit` |
| `access` | Usuarios, sesión, roles, claves de API, decisión única de permiso | `core`, `audit`, `tenancy` |
| `catalog` | Proveedor, credencial, modelo, despliegue, alias, capacidades, precios | `core`, `audit`, `tenancy`, `access`, `providers` |
| `providers` | Adaptadores: canónico ↔ protocolo del proveedor. Puro | `core`, `protocol` |
| `routing` | Elegir despliegue, reintentar, cortar. Trabaja sobre la instantánea. Puro | `core`, `protocol` |
| `usage` | Consumo, costo, presupuestos y límites | `core`, `protocol`, `audit`, `tenancy`, `access`, `catalog` |
| `gateway` | Plano de datos. Compone los anteriores | `core`, `protocol`, `tenancy`, `access`, `catalog`, `providers`, `routing`, `usage` |
| `installation` | Primer arranque, recuperación, copia | `core`, `protocol`, `audit`, `tenancy`, `access`, `catalog`, `providers`, `routing`, `usage` |
| `console` | Plano de control: pantallas | `core`, `audit`, `tenancy`, `access`, `catalog`, `usage`, `installation` |
| `api` | Plano de control: API de administración | `core`, `audit`, `tenancy`, `access`, `catalog`, `usage`, `installation` |

`config` compone la aplicación y ningún módulo lo importa.

Los módulos **puros** solo dependen entre sí: ni directa ni indirectamente llegan a un framework web o a la base de datos.

### Configuración

Solo por entorno. Una variable `KRONLLM_` desconocida impide arrancar: un nombre mal escrito no pasa por valor por defecto.

| Variable | Qué es |
|---|---|
| `KRONLLM_DATA_DIR` | Carpeta de datos, en ruta absoluta. Obligatoria |
| `KRONLLM_DATABASE_URL` | `postgresql://usuario:clave@servidor:puerto/base`. Sin ella, SQLite en la carpeta de datos |
| `KRONLLM_MASTER_KEY_FILE` | Clave maestra montada desde fuera. KronLLM la lee; no la crea ni la rota |
| `KRONLLM_PUBLIC_URL` | Dirección con la que se abre la consola, como `https://llm.example.com`. Con `https`, las cookies exigen conexión cifrada. Sin ella, la consola solo se podrá abrir desde el propio equipo |
| `KRONLLM_PRIVATE_PROVIDERS` | Modelos en tu propia red, como `ollama:11434,10.0.0.5:8000`. Sin ella, solo se sale a Internet |
| `KRONLLM_KEEP_REQUESTS_DAYS` | Días que se guarda el registro de cada petición, de 1 a 3650. Sin ella, 90. [Retención](#retención) |
| `KRONLLM_VALKEY_URL` | `redis://servidor:6379/0` o `rediss://`, con contraseña si hace falta. Obligatoria con más de una réplica de `gateway`. [Réplicas](#réplicas) |
| `KRONLLM_OTLP_ENDPOINT` | Dirección base del colector de trazas, como `http://otel:4318`; KronLLM añade `/v1/traces`. Sin ella, no hay trazas. [Trazas](#trazas) |
| `KRONLLM_METRICS_TOKEN_FILE` | Archivo con el token que pide `/metrics`, de 32 a 256 caracteres sin espacios. Sin ella, no hay métricas. [Métricas](#métricas) |

### Clave maestra

Un archivo, por defecto `master.key` en la carpeta de datos ([código](../core/master_key.py), [pruebas](../tests/test_core.py), [ADR-13](#adr-13)).

- **No se acepta en una variable de entorno:** se vería al inspeccionar el contenedor.
- **Si falta, KronLLM se detiene.** Solo la crea la instalación: generar otra escondería que lo guardado ya no se abre.
- **Rotar:** `kronllm rotate-master-key` añade una clave nueva, vuelve a cifrar cada credencial y retira la vieja. Si se corta, repetirla la termina. Cierra las sesiones de la consola, y las copias anteriores siguen necesitando la clave de entonces.
- **Con una clave externa,** pon la nueva en la primera línea del archivo, deja la vieja debajo, ejecuta la misma orden y quita la vieja.

### Copia y restauración

**La copia no lleva la clave maestra.** Guárdala aparte, una vez y después de cada rotación: sin ella la copia no se recupera, y con las dos se abren las credenciales ([código](../installation/backup.py), [pruebas](../tests/test_backup.py)).

| Orden | Hace |
|---|---|
| `kronllm backup ARCHIVO` | Copia la base en un solo archivo, también con `serve` en marcha, y dice qué clave maestra la abre |
| `kronllm restore ARCHIVO --key ARCHIVO` | La pone en una carpeta de datos sin base, junto con la clave. Sin `--key`, usa la que ya esté en su sitio |

- **Restaurar comprueba antes de dar nada por bueno:** que el archivo es una base de KronLLM entera, que no es de una versión más nueva y que la clave abre cada credencial. Si algo falla, la carpeta queda como estaba.
- **Una copia de una versión anterior** se pone al día al restaurarla.
- **No pisa:** ni una base que ya exista ni otra clave maestra. Hacer la copia no es un cambio y no deja hecho en la auditoría; restaurarla, sí.
- **Solo SQLite.** Con PostgreSQL, la copia la hacen `pg_dump` y `pg_restore`, y la clave maestra se guarda igual, aparte.
- **Con el Compose,** la copia se hace dentro del volumen y se saca con `docker compose cp`; se restaura con `docker compose run` en un volumen vacío. Las órdenes, en el [manual](integrar.md#copia).

### Salida de red

Quien registra un proveedor escribe su dirección, y KronLLM la llama desde dentro de tu red. Por eso hay una sola salida ([código](../core/net.py), [pruebas](../tests/test_net.py), [ADR-05](#adr-05)).

- **Se comprueba la IP al abrir cada conexión,** y se conecta a esa misma IP. Un nombre que cambia después de registrarlo no se cuela, y basta una IP prohibida para descartar las demás.
- **La red propia está cerrada** salvo los `servidor:puerto` de `KRONLLM_PRIVATE_PROVIDERS`. Solo a esos se puede ir sin TLS.
- **Los metadatos de las nubes no se pueden autorizar:** AWS, Azure, Google Cloud, Oracle, Alibaba y todo `169.254.0.0/16`.
- **El certificado se comprueba siempre,** contra el nombre y con las autoridades del sistema. Para una propia, `SSL_CERT_FILE`.
- **No se aceptan** redirecciones, respuestas comprimidas ni de más de 64 MiB, un valor de partida.
- **No se usan los proxies del entorno.** Un servidor que solo sale a Internet por un proxy todavía no puede usar KronLLM.

Cada error dice si pudo cobrarse, que es lo que decide si se [reintenta](#qué-se-reintenta):

| Error | ¿Salió la petición? |
|---|---|
| `Blocked`, `NotConnected` | No |
| `TimedOut`, `Interrupted` | Quizá: **pudo cobrarse** |
| `Unsafe` | Sí, y la respuesta no se acepta |

### Primer arranque y sesión

No hay usuario ni contraseña por defecto. Solo quien puede ejecutar órdenes en el servidor decide quién es el propietario ([código](../installation/services.py), [pruebas](../tests/test_installation.py)).

| Orden | Hace |
|---|---|
| `kronllm migrate` | Prepara o actualiza la base. La primera vez, crea la clave maestra; con propietario o credenciales ya guardadas, nunca |
| `kronllm setup-code` | Da un código para crear al propietario desde el navegador. Sirve una vez, dura 30 minutos y anula el anterior |
| `kronllm create-owner --email …` | Crea al propietario sin navegador |
| `kronllm recover-owner` | Cambia su contraseña, desbloquea la cuenta y cierra sus sesiones |

- **Nace uno.** Comprobar el código, gastarlo y decidir quién gana es una sola sentencia en la base: con 20 intentos simultáneos, uno.
- **La contraseña** se pide sin mostrarla o se lee de un archivo (`--password-file`); no se admite como argumento. Mínimo 15 caracteres, lo que [NIST](https://pages.nist.gov/800-63-4/sp800-63b.html) exige sin segundo factor, y sin reglas de composición.
- **Intentos:** 10 por cuenta y 50 por dirección cada 15 minutos; 10 para el código, en toda la instancia. Se cuentan en la base, antes de comprobar nada. En IPv6 cuenta la red `/64`.
- **La sesión** dura 12 horas desde que se entra, se use o no. Cambiar la contraseña o desactivar la cuenta la cierra. Toda página exige sesión salvo que declare lo contrario.
- **La pantalla** es la de la [consola](#consola): `/setup/` con el código y `/login/` después. Tras un proxy, todas las visitas parecerán venir de él hasta que el servidor sepa leer la dirección real.

### Consola

En `/` del mismo puerto: proveedores, alias, claves y consumo, sin terminal ([código](../console/views.py), [pruebas](../tests/test_console.py)). Con KronDesignSystem 0.2.1 y la marca `blandskron` mientras KronLLM no tenga la suya (P-02); claro u oscuro según el equipo.

| Página | Hace |
|---|---|
| `/setup/` | Crea al propietario con el código de `kronllm setup-code`. Una vez instalado, no existe |
| `/login/` | Entra, con los mismos límites de intentos |
| `/` | Los cuatro pasos hasta la primera respuesta, con la dirección de `/v1` |
| `/providers/` | Lista, añade o cambia un proveedor, y prueba su conexión, que no cuesta |
| `/aliases/` | Lista y publica un alias de un destino. Varios, en `kronllm.toml` |
| `/keys/` | Crea una clave, que se enseña una sola vez, y revoca |
| `/usage/` | Consumo por alias de 30 días, con su costo |

- **Los mismos servicios que la terminal,** así que valen las mismas reglas. La auditoría dice `console` y el identificador de la cuenta en `by`.
- **Permisos:** cada página pide el de su [rol](#roles-y-permisos); quien no lo tiene, 403. El propietario ve la organización por defecto y los demás, la primera de la que son miembros. Elegir entre varias ya se puede por la [API de administración](#api-de-administración); en la consola, todavía no.
- **Sin JavaScript** y con una política de contenido que no deja cargar nada de fuera ni nada en línea. Las páginas no se guardan en caché; los archivos de KronDesignSystem, sí, con la versión en la dirección.
- **Nada secreto vuelve:** una credencial no se enseña nunca, ni tras un error, y una clave de API solo en la respuesta que la crea.
- **KronDesignSystem es una copia** de `core.css`, la marca y las dos fuentes, con su suma ([lista](../console/assets.py)): no se sirve otra cosa. El 2026-12-30 eran idénticos en npm y en la versión de GitHub.
- **Lo que falta:** el registro de cada visita, que hoy solo tiene `/v1`, y entrar con OpenID Connect (T4-03).

### Alta de un proveedor

`kronllm apply` crea o cambia lo que dice `kronllm.toml` ([archivo](../catalog/declared.py), [servicios](../catalog/services.py), [pruebas](../tests/test_declared.py), [ADR-24](#adr-24)). El formato está en [integrar](integrar.md#1-poner-en-marcha-kronllm).

- **Todo o nada:** con un error, nada cambia. Repetirlo tampoco cambia nada, ni siquiera vuelve a cifrar la credencial.
- **Lo que el archivo no nombra se queda** y `apply` lo dice. Sin `credential_file`, se conserva la credencial guardada.
- **Un servidor en marcha lo nota solo,** en unos segundos.

| Tipo | Dirección | Credencial |
|---|---|---|
| `openai`, `groq`, `anthropic`, `gemini` | La conocida, salvo que se dé otra | Obligatoria |
| `ollama`, `openai-compatible` | Hay que darla; suele acabar en `/v1` | Opcional |

- **La credencial entra por un archivo,** en UTF-8 y sin nada más dentro. Se cifra, se puede sustituir y ninguna orden la enseña.
- **Está atada a su proveedor y a su dirección.** Al cambiar la dirección hay que volver a darla, y quien altere la base sin la clave maestra no puede enviarla a otro servidor.
- **Un alias lleva a un modelo de un proveedor.** Cambiar adónde lleva no toca las aplicaciones.
- **Cada proveedor es `local` o `external`,** su [frontera de datos](#adr-10): `boundary` en `kronllm.toml`. Sin decirlo es `external`, porque KronLLM no puede saber qué hay detrás de una dirección. Cambiarla es un cambio auditado.
- **Todavía no se borran** proveedores ni alias: se sustituyen.

**Probar la conexión** pide la lista de modelos, que no genera nada. Solo ocurre cuando alguien lo pide, y el resultado dice qué mirar:

| Resultado | Qué pasa |
|---|---|
| `ok` | Responde; trae los modelos que ofrece |
| `credential` | Rechaza la credencial, o no puede listar modelos |
| `address` | Dirección no permitida, o ahí no hay una API compatible |
| `unreachable` | No se puede conectar |
| `unavailable` | Responde con un error, limita las peticiones o no termina |

Un compatible que no tenga `/models` da `address` aunque funcione.

### Diagnóstico

`kronllm doctor` dice qué impide que una aplicación reciba respuesta ([código](../installation/doctor.py), [pruebas](../tests/test_declared.py)). Mira lo guardado, no `kronllm.toml`, y prueba la conexión con cada proveedor. No comprueba que `kronllm serve` esté en marcha. Termina con 1 si algo falla; un aviso no cuenta como fallo.

Con `--json` escribe `{"ok": …, "checks": […]}`. Cada elemento lleva `check`, `name`, `status` (`ok`, `warning` o `error`), `code`, `detail` y `fix`, que es cómo arreglarlo:

| `check` | `code`, además de `ok` |
|---|---|
| `configuration` | `invalid`. Solo aparece si falla |
| `database` | `unreachable`, `not_migrated` |
| `master_key` | `missing`, `invalid` |
| `provider` | `credential`, `address`, `unreachable`, `unavailable`, de la tabla anterior, y `credential_unreadable` |
| `alias` | `none`; como aviso, `model_not_listed` y `not_checked`, si falla su proveedor o no lista lo que se le pide, como Azure |
| `key` | `none` |

Si falla uno de los tres primeros, se detiene ahí: lo demás no se puede saber.

### Alias y sus revisiones

Un alias lleva a uno o varios destinos: un modelo de un proveedor cada uno ([código](../catalog/services.py), [orden](../routing/order.py), [pruebas](../tests/test_catalog.py)). Cada `apply` que lo cambia publica una revisión; las anteriores se guardan.

| Orden | Hace |
|---|---|
| `kronllm alias revisions asistente` | Sus revisiones, la más nueva primero, con sus destinos y cuál está en uso |
| `kronllm alias use asistente 3` | Vuelve a la revisión 3, o pasa a otra que exista. Las aplicaciones no se enteran |

- **Orden:** primero los de menor `priority`. Entre los de la misma, al azar según su `weight`: con 3 y 1, el primero va delante tres de cada cuatro veces.
- **Se usa el primero que puede cumplir lo pedido:** se salta uno que, según lo declarado, no admite lo que pide la petición o no cabe ([capacidades](#capacidades)). Si ninguno puede, el error es el del primero. Si el elegido falla, el siguiente, como dice [qué se reintenta](#qué-se-reintenta).
- **Permiso y frontera en cada destino:** una clave `--local` solo llega a los destinos locales del alias. `/v1/models` enseña lo que admiten los destinos a los que llega la clave, sin nombrarlos.
- **Mezclar locales y externos se declara** con `allow_external = true` ([ADR-10](#adr-10)). Sin eso, `apply` lo rechaza, y `alias use` no vuelve a una revisión que ahora los mezcla.
- **El archivo manda:** tras `alias use`, el próximo `apply` publica otra vez lo que dice `kronllm.toml`, si es distinto.

### Claves de API

Con ellas entra una aplicación ([código](../access/keys.py), [pruebas](../tests/test_keys.py)).

| Orden | Hace |
|---|---|
| `kronllm keys create app` | Crea una clave y escribe solo la clave, para guardarla en un archivo. Con `--alias`, que se repite, la limita a esos alias; con `--local`, a los que llevan a un proveedor `local`; con `--days`, caduca; con `--per-minute` y `--at-once`, limita su ritmo |
| `kronllm keys list` | Identificador, aplicación, estado, alias y caducidad. Nunca el secreto |
| `kronllm keys revoke kllm_…` | La anula. Admite el identificador o la clave entera, si es lo que se ha filtrado |

- **Se enseña una vez.** La clave es `kllm_<identificador>_<secreto>`, con 256 bits al azar, y solo se guarda su huella.
- **Sin `--alias` vale para todos,** también los que se creen después. Sin `--days` no caduca.
- **Con `--local`, nada sale de tu red por ningún alias** ([ADR-10](#adr-10), [pruebas](../tests/test_server.py)). Se mira la frontera del destino en cada petición y al listar: un alias externo responde como uno que no existe, aunque la clave lo nombre. Si un proveedor pasa a `external`, deja de llegar en 5 segundos como mucho.
- **Cambiarla sin cortes:** crea otra con el mismo nombre, ponla en la aplicación y revoca la anterior.
- **Ritmo** ([código](../routing/pace.py), [pruebas](../tests/test_pace.py)): `--per-minute` es un cubo de fichas, que deja gastar de golpe lo ahorrado en el último minuto; `--at-once` cuenta lo que está en curso, un stream mientras dura. Pasarse da 429 `rate_limited` con `retry-after`, antes de leer el cuerpo. Un destino de un alias también admite `per_minute` y `at_once`: si va al límite se usa el siguiente, y sin ninguno, 429. En memoria del proceso o, con varias réplicas, en [Valkey](#réplicas).
- **Revocar tarda 5 segundos como mucho.** El servidor comprueba las claves en memoria y las relee cada 2. La caducidad se mira en cada petición.
- **Sin base de datos** siguen valiendo las últimas claves leídas, y una revocación no llega hasta que vuelva.
- **Una clave mala no explica por qué lo es:** desconocida, revocada y caducada responden igual.

### Organizaciones y proyectos

Cada organización ve solo lo suyo: proveedores, alias, claves, precios, roles, consumo y auditoría ([código](../tenancy/services.py), [prueba de cruce](../tests/test_organizations.py)). La instalación crea una, `default`; las órdenes la usan si no se dice otra con `--org`.

| Orden | Hace |
|---|---|
| `kronllm orgs create ventas --name Ventas` | Crea una organización, con su proyecto principal |
| `kronllm orgs list` | Las organizaciones de la instancia |
| `kronllm --org ventas projects create web` | Crea un proyecto en esa organización |
| `kronllm --org ventas projects list` | Sus proyectos |
| `kronllm --org ventas keys create app --project web` | Una clave de ese proyecto; sin `--project`, del principal |
| `kronllm usage --by project` | El consumo por proyecto |

- **`--org` va antes de la orden** y vale para todas las que miran datos: `apply`, `doctor`, `keys`, `alias`, `usage`, `prices`, `members` y `projects`.
- **La prueba de cruce** llena dos organizaciones y comprueba que ninguna ruta de `/v1` ni ningún listado de la terminal enseña lo de la otra.
- **Quién puede crear organizaciones:** quien ejecuta órdenes en el servidor. Desde la consola o la API, todavía nadie.

### Mínimos

La organización fija qué destinos se pueden usar, si solo locales y un tope de salida; un proyecto solo los endurece ([código](../access/policy.py), [pruebas](../tests/test_policy.py)).

| Orden | Hace |
|---|---|
| `kronllm policy set --model casa/llama --max-output 2000` | Sustituye los de la organización. `--model` se repite; sin él, todos. `--local`, solo proveedores locales |
| `kronllm policy set --project web --local` | Los de un proyecto: lo que no dice lo hereda, y no puede aflojar lo de la organización |
| `kronllm policy show --project web` | Lo que vale para ese proyecto, ya sumado |
| `kronllm policy clear` | Los quita; con `--project`, solo los del proyecto |

- **Se suman al leer las claves:** cada clave lleva ya lo que vale para su proyecto. Los modelos que permiten los dos, local si lo pide cualquiera y el tope menor. Un cambio llega en 5 segundos como mucho.
- **Un destino no permitido no existe para esa clave:** ni se lista ni se usa, como un alias que no puede usar (A-08).
- **El tope de salida** se pone como `max_tokens` si la petición no lo dice, y si pide más, 400 `output_limit_exceeded`.

### Roles y permisos

Todo el plano de control pregunta a una sola decisión, `allowed(quién, permiso, organización)` ([tabla](../access/permissions.py), [con la base](../access/members.py), [pruebas](../tests/test_permissions.py)). Deniega por defecto: un permiso o un rol que no reconoce no da nada, y una cuenta desactivada no tiene nada.

| Rol | Puede |
|---|---|
| `admin` | Todo en su organización: roles, proveedores y credenciales, alias, claves, consumo y auditoría |
| `developer` | Ver, alias, claves y consumo |
| `viewer` | Ver y consumo |

| Orden | Hace |
|---|---|
| `kronllm members list` | Cada cuenta con su rol en la organización |
| `kronllm members grant correo rol` | Da o cambia el rol de una cuenta que ya existe |
| `kronllm members revoke correo` | Le quita el rol: deja de ver la organización |

- **Un rol por organización,** y solo vale en ella: un `admin` de una es nadie en otra.
- **Nadie concede lo que no tiene,** ni cambia ni quita el rol de quien tiene algo que él no tiene (A-12). Hace falta el permiso de roles.
- **El propietario de la instancia no es un rol:** lo da solo la instalación y lo tiene todo, en todas. Ningún rol de organización llega a la instancia, y nada de fuera lo concede.
- **La terminal puede todo,** como hasta ahora: quien ejecuta órdenes en el servidor ya controla la instancia.
- **Cada cambio se audita** con quién lo hizo (`terminal` o su cuenta) y sin correos.
- **Hoy solo las cuentas locales tienen rol,** y la única que se crea es la del propietario. Las del equipo llegan con OpenID Connect (T4-03). La consola y la API de administración ya preguntan aquí.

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

**Hoy** ([código](../gateway/app.py), [pruebas](../tests/test_server.py)) se elige el destino como dice [Alias y sus revisiones](#alias-y-sus-revisiones) y se reintenta como dice [qué se reintenta](#qué-se-reintenta). El presupuesto del dibujo se reserva como dice [Costos y presupuestos](#costos-y-presupuestos). `kronllm serve` atiende en `127.0.0.1:8070`; con `--host 0.0.0.0`, desde fuera del equipo, y entonces hace falta un proxy con TLS.

1. **Instantánea.** Claves, permisos, alias y credenciales se leen de una copia inmutable en memoria que se renueva al cambiar la configuración. Revocar una clave surte efecto en 5 segundos como máximo. Las credenciales se recuerdan abiertas mientras no cambien, así que rotar la clave maestra no para el servidor. Una que no se pueda abrir solo deja sin servicio a sus alias.
2. **Permiso en cada destino.** Se comprueba en todos los despliegues candidatos, también en los de fallback.
3. **Sin contenido por defecto.** Se registran metadatos, no prompts ni respuestas ([ADR-12](#adr-12)).
4. **Nada tras el primer dato.** Un fallo anterior sale con su código HTTP. Si el stream se corta con contenido ya enviado, se emite un error y se cierra. No se cambia de proveedor a mitad de una respuesta.
5. **Cancelación.** Si la aplicación se desconecta, se corta la conexión con el proveedor y se liquida lo consumido.

### Si falla la base de datos

**Hoy** se sigue con lo último leído, sin hacer esperar a nadie; si no se había leído nada, 503. `/health/ready` responde 503 ([pruebas](../tests/test_server.py)). **No reinicies por eso:** el proceso perdería la copia con la que sigue atendiendo.

**El consumo espera en memoria,** hasta 10 000 peticiones ([código](../usage/recorder.py), [pruebas](../tests/test_usage.py)). Llena, chat y embeddings responden 503 `unavailable`: aceptar más sería gastar sin poder contarlo. Al volver la base se guarda todo.

**Lo que espera** se publica en [`kronllm_usage_pending`](#métricas). **Lo que falta:** rechazar con 503 lo que tenga presupuesto o límite estricto.

## API

| Ruta | Para | Llega en |
|---|---|---|
| `/v1/models`, `/v1/chat/completions`, `/v1/embeddings` | Aplicaciones, con cualquier SDK de OpenAI | 0.1 |
| `/health/live`, `/health/ready` | Operación | 0.1 |
| `/api/v1/…` | [Administrar por programa](#api-de-administración) | Ya |
| `/metrics` | Operación, con su propio token | Ya |

Los campos que admite el chat están en [integrar](integrar.md#3-ceñirse-al-contrato).

- **`model`** es siempre un alias permitido. Nunca una URL ni una credencial.
- **Errores** con la forma de OpenAI y códigos propios estables. Están en [integrar](integrar.md#rutas-y-errores). El texto original del proveedor no se reenvía: puede llevar datos de la cuenta.
- **Los SDK de OpenAI repiten solos cualquier 5xx.** Lo que pudo cobrarse lleva `x-should-retry: false`, que el de Python respeta ([prueba](../tests/test_contract.py)).
- **Cabeceras de respuesta:** hoy, `X-Request-Id`, `X-Correlation-Id` si se recibió uno válido y `X-KronLLM-Dropped-Params`. Llegarán `X-KronLLM-Model` y `X-KronLLM-Attempts`.

### API de administración

En `/api/v1`, servida con la consola: lo mismo que ella, por programa, y la auditoría con filtros y exportación ([código](../api/views.py), [pruebas](../tests/test_api.py)).

| Ruta | Permiso | Hace |
|---|---|---|
| `GET /api/v1/organizations` | — | Las organizaciones que ves, con lo que puedes en cada una |
| `GET …/{org}/providers` · `PUT …/providers/{nombre}` | ver · proveedores | Lista; crea o cambia, con `kind`, `base_url`, `boundary` y `credential` |
| `POST …/providers/{nombre}/check` | proveedores | Prueba la conexión, que no cuesta |
| `GET …/{org}/aliases` · `PUT …/aliases/{nombre}` | ver · alias | Lista; publica un destino con `provider` y `model` |
| `GET`, `POST …/{org}/keys` · `POST …/keys/{id}/revoke` | ver · claves | Lista, crea (la clave solo en esa respuesta) y revoca |
| `GET …/{org}/usage?days=30&by=alias` | consumo | Totales, también por `key`, `provider` o `project` |
| `GET …/{org}/audit` | auditoría | Los hechos de esa organización |
| `GET /api/v1/audit` | propietario | Toda la instancia; `organization=` acota |

`…/{org}` es `/api/v1/organizations/{identificador}`; la organización por defecto es `default`.

- **Se entra con un token de administración** de una persona, `Authorization: Bearer klat_…`, que se crea en la página API de la consola. Caduca a los 7, 30 o 90 días, se revoca allí y solo se guarda su huella. Puede lo que pueda su cuenta **en cada petición**: quitarle un rol se nota en la siguiente.
- **Ni una clave de aplicación ni la sesión de la consola** abren `/api/v1` (ADR-07). Sin cookies no hay falsificación de peticiones que temer.
- **Una organización que no ves no existe** para ti: 404, igual que una que no existe. Si la ves pero te falta el permiso, 403.
- **Errores:** `{"error": {"code": …, "message": …}}`, con códigos estables: `invalid_admin_token`, `not_found`, `forbidden`, `invalid_json`, `invalid_field`, `invalid_parameter`, `invalid_provider`, `invalid_alias`, `invalid_key` y `method_not_allowed`.
- **Auditoría:** `action`, `actor` y `target` exactos; `since` incluida y `until` excluida, en ISO 8601 y, sin zona, UTC. Del más antiguo al más reciente, de 100 en 100 (`limit` hasta 1000) y `after` con el `next` de la página anterior. `format=csv` o `jsonl` exporta todo lo que cumple los filtros; en CSV, una celda que empezaría por `=`, `+`, `-` o `@` lleva delante `'` para que una hoja de cálculo no la ejecute.
- **Cada cambio** pasa por los mismos servicios que la terminal y la consola, con `api` y la cuenta en la auditoría.
- **Lo que falta:** crear organizaciones, roles y mínimos, que siguen en la terminal, y el esquema OpenAPI.

### Parámetros no admitidos

Descartar un campo en silencio cambia resultados sin avisar; rechazarlo todo impide cambiar de modelo. Se distingue por efecto ([ADR-08](#adr-08)):

| Tipo | Ejemplos | Por defecto |
|---|---|---|
| Cambia el contrato | `tools`, `response_format`, `n`, imágenes, `strict` | 400 `unsupported_capability`, o se excluye el despliegue si hay otro |
| Ajuste de estilo | `temperature`, `top_p`, `seed`, penalizaciones | Se omite y se avisa en `X-KronLLM-Dropped-Params` |

Cada alias puede endurecerlo a «rechazar siempre».

## Modelo canónico

Un mensaje es una lista de bloques: texto, imagen, llamada, resultado, razonamiento, rechazo y opaco ([código](../protocol/model.py), [ADR-06](#adr-06)). Traducir devuelve siempre el resultado **y sus pérdidas**, con un efecto:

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
| Respuesta en JSON con esquema | Igual | Igual | Igual; `contract` con `strict`: ignora partes del esquema |
| Respuesta en JSON sin esquema | Igual | `contract`: siempre lo exige | Igual |
| Descripción de ese esquema | Igual | `context` | `context` |
| `temperature`, `top_p` | Igual | `style`: retirados en la API `2026-10-21` | Igual |
| `seed` | Igual | `style` | Igual |
| Esfuerzo de razonamiento | Igual | `style` en `minimal` | `style` en `none` y `max` |
| Ver el razonamiento | `style`; algunos compatibles lo enseñan | Resumen | Resumen |
| Razonamiento de **otro** proveedor | `context` | `context` | `context` |
| Límite de salida sin indicar | Igual | Obligatorio: lo pone el catálogo | Igual |

Entre los que hablan Chat Completions también hay diferencias ([perfiles](../providers/profiles.py), [pruebas](../tests/test_sending.py)):

| Se pide | OpenAI | Groq | Ollama | Otro compatible |
|---|---|---|---|---|
| `tool_choice` distinto de `auto`, `strict`, una sola llamada a la vez, imagen por dirección | Igual | Igual | `contract`: lo ignora | Igual: no se puede saber |
| `tool_choice: none` | Igual | Igual | `context`: se envía sin herramientas | Igual |
| Detalle de una imagen | Igual | Igual | `style` | Igual |
| JSON con esquema, en streaming o con herramientas | Igual | `contract`: dice que no lo admite | Igual | Igual |
| Descripción de ese esquema | Igual | Igual | `context`: no la lee | Igual |
| Tamaño de los embeddings | Igual | `contract`: no lo documenta | Igual | Igual |

**Groq** puede mezclar el razonamiento con el texto, entre `<think>` y `</think>`, en los modelos que lo hacen por defecto. Pedirlo aparte depende del modelo, así que queda para cuando haya [capacidades](#capacidades).

**Si el modelo no admite `response_format`,** lo dice el proveedor: su 400 señala ese campo y sale como `unsupported_capability`, no como un rechazo cualquiera ([código](../providers/compatible.py)). Si no lo señala, sale como `provider_rejected`. Saberlo antes de enviar también es cosa de las capacidades.

Al recibir, se declaran como `context` las citas de Gemini y las herramientas que ejecuta el proveedor. Hacia Chat Completions no caben una imagen generada ni los finales `paused`, `failed` y `other`: son un error, no un `stop` falso.

**Consumo.** Anthropic no suma la caché a la entrada y Gemini no suma el razonamiento a la salida. En el canónico, los totales incluyen sus partes, como piden las convenciones de OpenTelemetry; lo no informado es desconocido.

**Nombres ajenos.** El campo o el código que escribe un cliente o un proveedor solo se repite en un error o un aviso si son letras y guiones bajos, 40 como mucho; si no, «desconocido». Una clave pegada donde no toca no llega a un registro ([prueba](../tests/test_canonical.py)).

## Proveedores

Un adaptador traduce en los dos sentidos, clasifica errores y declara qué sabe hacer. No conoce organizaciones, claves de API, presupuestos ni la base de datos.

El adaptador **prepara y lee** ([contrato](../providers/adapter.py)); quien envía es [el núcleo](../gateway/attempt.py). Así la protección de red, los tiempos y los registros no dependen de cada adaptador. Hay tres: compatible con OpenAI, Anthropic Messages ([código](../providers/anthropic.py), [pruebas](../tests/test_anthropic.py)) y Gemini nativo ([código](../providers/gemini.py), [pruebas](../tests/test_gemini.py)).

- **Un intento es una petición.** Aquí no se repite nada; el fallo dice de qué clase es y con eso se decidirá si se [reintenta](#qué-se-reintenta).
- **Lo que rompe el contrato se rechaza antes de enviar,** sin gastar.
- **Con un 200 empezado, todo fallo pudo cobrarse,** también una respuesta ilegible o con menos vectores que textos.
- **El texto de error del proveedor no se guarda,** solo su código si son letras y guiones bajos.
- **Salir de un stream corta la conexión** con el proveedor.
- **Los embeddings** se piden en base64, que ocupa menos, salvo a un compatible desconocido. Se lee cualquiera de las dos formas.

Las [pruebas](../tests/test_sending.py) son las mismas para los cuatro tipos compatibles, y las de Anthropic y Gemini van aparte; todas usan un **servidor simulado** y pruebas del modelo canónico con ejemplos publicados. Con una credencial válida no se ha probado ninguno, ni con un Ollama real (P-04).

**Anthropic** ([hechos](#hechos-de-los-proveedores)):

- **Versión `2026-10-21`,** en `anthropic-version`, y la clave en `Authorization: Bearer`.
- **`max_tokens` es obligatorio:** si la aplicación no lo pide, 4096. El [catálogo](#capacidades) sabe el máximo de cada modelo, pero no se usa aquí: pedir el máximo dejaría al modelo escribir mucho más sin que la aplicación lo pidiera.
- **`temperature`, `top_p` y `seed` no se envían,** porque esa versión los rechaza; la respuesta lo dice en `x-kronllm-dropped-params`.
- **El razonamiento vuelve con su firma,** y la caché se cuenta: leída y escrita, sumadas a la entrada como en los otros protocolos.
- **No tiene embeddings:** pedirlos a uno de sus alias es un 400 `unsupported_capability`, sin enviar nada.
- **Un tope de gasto** (`error.details.error_code`) es `provider_quota`, aunque llegue como 429.

Tres formas de añadir un proveedor, de menos a más trabajo:

1. **Por configuración:** uno compatible con OpenAI, sin código.
2. **Un perfil** en [providers/profiles.py](../providers/profiles.py): dirección y diferencias conocidas, y su prueba.
3. **Un adaptador:** traducción propia. Uno externo se instala en una **imagen derivada**, nunca desde la consola.

**Gemini** (documentación oficial consultada el 2027-01-02; [referencia de generación](https://ai.google.dev/api/generate-content), [modelos](https://ai.google.dev/api/models), [embeddings](https://ai.google.dev/api/embeddings), [errores](https://ai.google.dev/gemini-api/docs/troubleshooting)):

- Dirección por defecto `https://generativelanguage.googleapis.com/v1beta`, con la credencial protegida en `x-goog-api-key`, nunca en la URL.
- `generateContent` para respuestas completas y `streamGenerateContent?alt=sse` para streaming. El nombre del modelo, con o sin prefijo `models/`, se valida como un solo segmento; no elige una ruta ni parámetros.
- La consulta de modelos pide hasta 1000 elementos; una respuesta paginada no se trata como una lista completa ni se cobra una generación.
- Vectores mediante `batchEmbedContents`: uno por texto, con `embedContentConfig.outputDimensionality` cuando se pide, y sin truncamiento automático. Si no hay consumo informado, sigue desconocido. No se inventa el nombre de modelo en la respuesta nativa.
- En las familias Gemini 3.5–3.8 Flash y Gemini 4 que documentan ignorar `temperature` y `topP`, se omiten y se declara la pérdida de estilo.
- Se mantiene la traducción canónica de firmas, herramientas y consumo. No se ejecutan herramientas del proveedor ni se exponen sus mensajes de error. Se probó con HTTP simulado; la aceptación de modelos reales, firmas y parámetros depende de P-04. Las capacidades del catálogo para Gemini quedan en T2-09.

## Capacidades

Por **modelo y destino**, no por proveedor. Cada dato dice de dónde sale: del catálogo de KronLLM, de una comprobación o de quien administra, que manda sobre los demás. **Lo desconocido no se trata como admitido.** Comprobar puede costar dinero: nunca es automático.

La ventana de contexto se estima antes de enviar y se rechaza lo que con seguridad no cabe. KronLLM no recorta ni resume mensajes.

Hoy los datos salen de dos sitios ([código](../providers/capabilities.py)):

1. **Lo que quien administra declara** en cada destino de `kronllm.toml` (`tools`, `images`, `json_schema`, `temperature`, `context_window` y `max_output_tokens`), con origen `declared`. Manda sobre el catálogo.
2. **El catálogo de KronLLM** ([datos](../providers/known.py), [pruebas](../tests/test_known.py)): los modelos más usados de Anthropic, OpenAI, DeepSeek y Mistral, con origen `catalog`, la página de su proveedor (`url`) y el día en que se leyó (`checked`). Solo trae lo que esa página dice; lo demás sigue desconocido. Se busca por tipo de proveedor y nombre exacto del modelo: un despliegue de Azure o un modelo servido por otro no se reconoce.

`/v1/models` enseña cada dato con su origen. Un dato del alias queda como del catálogo solo si ningún destino lo declaró. Para reservar [presupuesto](#costos-y-presupuestos) solo cuenta el `max_output_tokens` declarado: el del catálogo es el máximo del modelo y apartaría de más. KronLLM todavía no comprueba modelos a petición.

- **Lo desconocido se envía y decide el proveedor.** No se supone admitido: no aparece en `/v1/models`, y si el proveedor lo rechaza, el error lo dice. Rechazarlo de entrada dejaría sin herramientas a todo alias sin declarar, también a los de Ollama del manual.
- **Lo declarado como no admitido no se envía.** Herramientas, imágenes y un esquema dan 400 `unsupported_capability`; `temperature` y `top_p` se omiten y se avisa en `X-KronLLM-Dropped-Params`.
- **El contexto se estima por debajo:** los bytes de los textos y las herramientas entre 16, sin las imágenes, más `max_tokens`. Si supera `context_window`, o `max_tokens` supera `max_output_tokens`, 400 `context_length_exceeded` con `param`.

## Enrutado

Primero se filtra y después se elige: permitido para la clave, dentro de la [frontera de datos](#adr-10), capaz de lo que se pide, sano y con cupo. Ningún ahorro justifica un destino no permitido. La decisión y los descartes quedan en el registro.

### Qué se reintenta

| Fallo | ¿Mismo despliegue? | ¿Otro despliegue? |
|---|---|---|
| No se llegó a conectar | Sí | Sí |
| 429 momentáneo, 503, 529, 498 de Groq | Sí, respetando `retry-after` | Sí |
| 429 por tope de gasto, 401, 402, 403 | No | Sí, y se alerta |
| 500 o 502 recibido | No | Una vez |
| 408 o 504 recibido, tiempo agotado o conexión cortada tras enviar: **pudo cobrarse** | No | Solo si el alias lo permite |
| 400, contenido rechazado | No | No |
| Con contenido ya enviado al cliente | No | No |
| Petición con herramientas que ejecuta el proveedor | Solo si no se llegó a conectar | Igual |

**Hoy** ([reglas](../routing/retry.py), [código](../gateway/app.py), [pruebas](../tests/test_retries.py)) se cumple la tabla salvo la última fila: KronLLM todavía no envía herramientas que ejecute el proveedor.

- Dos reintentos como máximo por petición, en total, y siempre dentro del plazo del cliente.
- **Con otro destino esperando, el mismo se repite una vez:** los dos reintentos no se gastan en uno que no responde.
- **Lo que pudo cobrarse** pasa a otro destino solo con `retry_uncertain = true` en el alias. Al mismo, nunca.
- **Si KronLLM ya repitió,** la respuesta lleva `x-should-retry: false`: el SDK no lo repite además, y el proveedor no recibe seis intentos en vez de tres.
- **Lo que solo arregla quien administra** (credencial, saldo, modelo que no existe) deja un aviso en el registro, `kronllm.provider`, sin contenido.
- **Espera:** exponencial y con azar completo: entre cero y `0,5 s × 2ⁿ`, 8 s como mucho. `retry-after` manda sobre ella; si no cabe en el plazo, no se espera: otro despliegue o error. Un 429 no se clasifica solo por su número.
- **Repetir un 502 o un 504 en el mismo sitio, como hacen muchos clientes, puede pagar dos veces.** Por eso no se hace ([ADR-09](#adr-09)).
- Cada intento se registra y se paga por separado.
- **Frontera de datos** ([ADR-10](#adr-10)): cada despliegue es `local` o `external`. De local a externo no se pasa jamás salvo que el alias lo declare.

### Tiempos límite

Valores de partida, todavía fijos ([pruebas](../tests/test_server.py)). Serán ajustables por despliegue: un modelo local que tarde más de 2 minutos en cargar hoy falla en streaming.

| Tiempo | Partida | Si vence |
|---|---|---|
| Conectar | 5 s | Se reintenta: no se envió nada |
| Primer dato, solo con streaming | 120 s | Pudo cobrarse |
| Entre datos, contando los de actividad | 60 s | Pudo cobrarse; si ya se envió contenido, error dentro del stream |
| Total | 600 s | Igual |

Sin streaming, el primer dato ya es la respuesta entera: solo la limita el total, que coincide con el que traen los SDK de OpenAI. Recibir la petición tiene su propio límite, de 60 s y 20 MiB.

### Cortes

Uno por despliegue. Cuenta por separado dos clases de fallo:

| Clase | Qué cuenta |
|---|---|
| Disponibilidad | Sin conexión, 5xx, tiempos agotados |
| Calidad | Un 200 vacío, con final `failed` o que incumple el JSON Schema pedido |

- **No cuentan** un rechazo, una abstención, un final por longitud, un 400 ni una cancelación.
- **Una sola clave no abre un corte para las demás:** bastaría un esquema imposible para dejar sin servicio a otra organización. Hacen falta fallos de varias claves; si vienen de una, el corte es solo suyo.
- Un corte **desvía lo siguiente**; no repite lo ya cobrado.

**Hoy** ([código](../routing/breaker.py), [pruebas](../tests/test_breaker.py)), en memoria del proceso o, con varias réplicas, en [Valkey](#réplicas):

- **Se abre** con 5 fallos seguidos de una clase, contados una vez por petición y destino: los reintentos no los multiplican. Dura 30 segundos; después pasa una sola petición de prueba. Si va bien, se cierra; si falla, otra pausa.
- **Por destino:** organización, proveedor y modelo. Lo comparten los alias que llevan al mismo.
- **De una sola clave,** el corte es solo suyo; las demás siguen llegando.
- **Calidad:** una respuesta sin texto ni llamadas, o con final `failed`. Si se pidió JSON, que no sea un objeto o que le falte un campo de `required`. Del esquema solo se mira eso, y en streaming no se mira.
- **Si todos los destinos de un alias están cortados,** 503 `provider_paused`, con `retry-after` hasta la próxima prueba. Nada llega al proveedor.

### Réplicas

Con `KRONLLM_VALKEY_URL`, varias réplicas de `gateway` comparten el ritmo, la concurrencia y los cortes, en Valkey o Redis ([código](../core/valkey.py), [reparto](../routing/shared.py), [pruebas](../tests/test_valkey.py)). Se comportan como una sola.

- **Sin él, la segunda réplica no arranca:** la que atiende tiene una fila con arrendamiento en la base, y otra con la misma base se detiene diciendo que falta `KRONLLM_VALKEY_URL` ([código](../gateway/replica.py)). El mismo equipo con el mismo puerto la vuelve a tomar al reiniciarse, y otro espera hasta 35 segundos a que caduque la de una réplica que murió sin dejarla. Restaurar una copia borra los arrendamientos que traía.
- **Cada operación es un guion Lua,** con el reloj de Valkey: sin carreras entre réplicas ni relojes que coincidan.
- **Un hueco de concurrencia caduca solo** al cumplirse el plazo total de una petición más un minuto, si la réplica que lo tenía muere sin liberarlo.
- **Sin nada legible:** las claves son huellas SHA-256 de lo que identifican. Ni claves de API, ni organizaciones, ni contenido.
- **Si Valkey no responde,** una clave o un destino con ritmo da 503 `unavailable`: aplicarlo por réplica sería multiplicarlo. Los cortes dejan pasar y no cuentan. Al arrancar, sin Valkey, `serve` se detiene.
- **Probado** con Valkey 9.2 en la CI y con Redis 7 en local.

### Duplicados

Con `Idempotency-Key` ([código](../gateway/idempotency.py), [pruebas](../tests/test_idempotency.py)), en memoria de cada proceso, también con varias réplicas: compartirlo guardaría respuestas fuera del proceso ([ADR-12](#adr-12)). Con varias, la misma clave repetida en dos réplicas puede llegar dos veces al proveedor.

- **La clave** es la clave de API, la ruta y la cabecera. El cuerpo se compara por su huella SHA-256, sin importar el orden de los campos.
- **La primera** va al proveedor; las que llegan mientras tanto esperan, hasta el tiempo límite total, y reciben la misma respuesta, también un stream entero, con `idempotent-replayed: true`. Si pasa el tiempo, 409 `idempotency_in_progress`.
- **Con otro cuerpo,** 422 `idempotency_key_reused`.
- **No se guarda** lo que se puede repetir sin coste, un 429 o un 503, ni una respuesta cortada porque la aplicación se fue. Lo demás, errores incluidos, 24 horas y hasta 10 000 respuestas.
- **El ritmo de la clave** se cuenta antes: una repetición también gasta una ficha.

## Costos y presupuestos

Los importes son decimales exactos, nunca coma flotante, y cada uno dice de dónde sale: `reported` (lo dio el proveedor), `calculated` (tokens informados × precio), `estimated` (sin consumo informado) o `unknown` (sin precio). **Desconocido no es cero.** Cada registro guarda la versión del precio usada; cambiar un precio no reescribe el pasado.

**Precios** ([código](../catalog/prices.py), [pruebas](../tests/test_prices.py)): se declaran en `kronllm.toml`, uno por modelo y fecha, y `kronllm prices` los enseña.

```toml
[[prices]]
provider = "nube"            # el nombre del proveedor en este archivo
model = "llama-3.3-70b"
currency = "USD"
input = "0.59"               # por millón de tokens, entre comillas: exacto
output = "0.79"
cache_read = "0.30"          # opcionales
source = "https://…"         # de dónde sale: su página o el contrato
since = 2026-12-01           # desde cuándo vale; una fecha es en UTC
```

- **No se cambian:** otro importe con la misma fecha se rechaza; un precio nuevo es otra versión con otra fecha. Repetir `apply` no añade nada.
- **Cada petición guarda el precio que valía al empezar** y lo que costó con él. Un precio nuevo, aunque tenga una fecha pasada, no reescribe lo guardado.
- **Desconocido no es cero:** sin precio para ese proveedor y modelo, sin tokens informados, o con tokens de caché sin su precio, el costo queda `unknown`. Lo que no llegó a ningún proveedor cuesta 0. Si el proveedor no informa la caché, toda la entrada va a precio de entrada.
- **Exacto en SQLite y PostgreSQL:** precios y costos se guardan como enteros en milmillonésimas de la moneda, redondeando hacia arriba. `kronllm usage` suma por moneda y cuenta las peticiones sin precio; `--each` da el costo de cada una.
- **Hoy** `calculated`, `estimated` y `unknown`. `reported` llegará cuando un proveedor dé el importe.

**Presupuestos** ([código](../usage/budgets.py), [pruebas](../tests/test_budgets.py)): un límite al mes, en una moneda, para la organización, un proyecto o una clave.

| Orden | Hace |
|---|---|
| `kronllm budgets set 50 USD` | Pone o cambia el de la organización. Con `--project web` o `--key kllm_…`, el de ese proyecto o esa clave |
| `kronllm budgets list` | Cada uno con lo gastado y lo reservado este mes |
| `kronllm budgets remove USD` | Lo quita; también con `--project` o `--key` |

1. **Reservar** antes de enviar: el mayor costo posible entre los destinos del alias, con la entrada estimada (4 bytes por token) y la salida máxima: `max_tokens`, el `max_output_tokens` declarado o, sin ninguno, 4096. Una sentencia condicional por nivel, todas en una transacción: si un nivel no llega, ninguno queda reservado y la respuesta es 429 `budget_exceeded`, sin llegar al proveedor.
2. **Liquidar** al guardar la petición, con su costo real. Si no se sabe, con lo reservado, como `estimated`.
3. Una reserva abandonada caduca a los 15 minutos y se liquida como `estimated` en la siguiente reserva.

- **Sin precio no se acota:** con presupuesto, un destino sin precio en esa moneda no se usa. Si no queda ninguno, 503 `budget_unpriced`.
- **Exactos en los dos motores:** importes enteros y una sentencia que solo suma si cabe. La prueba lanza 30 reservas a la vez contra un límite de 10.
- **El mes** es el natural, en UTC: el primero de cada mes se empieza de cero.
- **El costo real puede pasar de lo reservado,** por reintentos o por una salida sin límite. Se liquida el real, y la siguiente petición ya no cabe.

**Avisos** ([código](../gateway/notify.py), [pruebas](../tests/test_alerts.py)): al llegar a un porcentaje del límite, un POST al webhook de la organización. Por defecto, al 80 % y al 100 %; con `budgets set … --alert 50 --alert 90`, otros.

| Orden | Hace |
|---|---|
| `kronllm webhook set https://…` | Pone o cambia la dirección y escribe solo el secreto nuevo, para guardarlo sin enseñarlo |
| `kronllm webhook show` | La dirección. El secreto no se vuelve a enseñar |
| `kronllm webhook remove` | Lo quita. Los avisos se siguen anotando, sin enviar |

```json
{"id": "alert_12", "type": "budget.threshold", "budget": "proyecto web", "currency": "USD", "limit": "50", "spent": "40.2", "threshold": 80, "month": "2026-12"}
```

- **Una vez por umbral y mes:** se anota al liquidar, y una restricción única impide repetirlo.
- **Firmado** en `x-kronllm-signature: t=<segundos>,v1=<HMAC-SHA256 en hex>`, sobre `<segundos>.<cuerpo>`, como Stripe. El receptor rechaza una firma vieja, y deduplica por `x-kronllm-event-id`: si no responde 2xx, se repite a los 1, 2, 4 y 8 minutos, cinco intentos en total.
- **El secreto se guarda cifrado** con la clave maestra, atado a la dirección, y `rotate-master-key` lo vuelve a cifrar.
- **La dirección pasa por la misma salida de red** que los proveedores (A-04): sin redirecciones y sin redes privadas que no autorice quien instala.
- **Con varios procesos,** cada aviso lo aparta uno durante un minuto: no se envía dos veces a la vez.
- **Por correo, todavía no:** haría falta un servidor SMTP.

## Dominio

| Entidad | Reglas esenciales |
|---|---|
| **Organization**, **Project** | Existe siempre una de cada por defecto. Toda fila de cliente lleva `organization`, no nula, desde la primera migración. Consultarla sin decir cuál es un error, también en producción ([código](../tenancy/scope.py)) |
| **Application** | Identidad de servicio de un proyecto. No es una persona ni entra en la consola. Hoy es el nombre de la clave |
| **ApiKey** | De un proyecto. Alias permitidos, caducidad y revocación; alcances y límites, después ([detalle](#claves-de-api)) |
| **Provider** | De una organización; compartirlo entre varias se decidirá en E4. La dirección la fija un administrador, nunca una petición |
| **Credential** | Una por proveedor, cifrada. Se sustituye; no se vuelve a enseñar |
| **Deployment** | Un modelo en un proveedor con una credencial. Lleva frontera de datos, región y límites |
| **Alias** | Nombre estable que usan las aplicaciones, con revisiones: publicar crea una y volver atrás es elegir otra |
| **RequestRecord**, **Attempt** | Metadatos, consumo, costo y decisión. Nunca secretos; contenido, solo si el proyecto lo activa |
| **PriceVersion** | Inmutable, con vigencia, moneda y origen |

## Identidad

Las aplicaciones entran con una clave de API; el propietario, con su cuenta local. Desde la 0.4, el equipo entra con OpenID Connect: KronIAM u otro. Con KronIAM se sigue su [contrato](https://github.com/Blandskron/KronIAM/blob/main/docs/guias/contrato.md): la persona es su `sub`, no su correo, y ser propietario de la instancia nunca llega de fuera.

## Observabilidad

### Registros

`kronllm serve` escribe en la salida estándar una línea JSON por petición, al terminarla ([código](../core/logs.py), [pruebas](../tests/test_logs.py)). Las demás órdenes hablan con una persona y no la usan.

```json
{"time": "2026-12-28T10:15:03.120+00:00", "level": "INFO", "logger": "kronllm.request", "message": "petici\u00f3n", "request_id": "9f0c…", "method": "POST", "route": "/v1/chat/completions", "key": "kllm_4k2x…", "alias": "asistente", "stream": true, "status": 200, "duration_ms": 812.4}
```

- **Lista cerrada:** no se tacha lo sensible, se escribe solo lo que se sabe que no lo es. Quedan fuera la dirección pedida, las cabeceras, el modelo si no existe o la clave no puede usarlo, y la IP de quien llama, que es un dato personal.
- **`key`** es la parte pública de la clave, la que enseña `kronllm keys list`.
- **`code`** es el del [error](integrar.md#rutas-y-errores), también si llegó a mitad de un stream que empezó con 200. `client_closed` es que la aplicación se fue; sin nada enviado, con estado 499.
- **De otra biblioteca** se anota dónde avisó, no su texto: puede citar contenido. De una excepción, su tipo y su sitio.
- **No se anotan** las sondas que van bien. Una petición que ni siquiera es HTTP la rechaza Uvicorn, sin identificador.

**Correlación:** `X-Request-Id` lo genera siempre KronLLM, va en toda respuesta y está en cada línea de esa petición. El `X-Correlation-Id` recibido se devuelve y se anota aparte si es hexadecimal con guiones, de 16 a 36 caracteres: un UUID o una traza de W3C. Otro se ignora, porque ahí cabría una clave.

### Salud

Sin clave ([código](../installation/health.py), [pruebas](../tests/test_server.py)).

| Sonda | Mira | Úsala para |
|---|---|---|
| `/health/live` | Nada externo: `{"ok": true}` | Reiniciar |
| `/health/ready` | Base, migraciones y clave maestra: 200, o 503 con `{"ok": false, "failing": ["database"]}`. También `migrations` y `master_key` | Enviar tráfico o avisar |

Un proveedor caído nunca hace fallar `ready`: reiniciar no lo arregla. Muchas sondas seguidas comparten una lectura cada 2 segundos.

### Auditoría

`kronllm audit` escribe cada cambio administrativo, uno por línea en JSON y del más antiguo al más reciente ([código](../audit/services.py), [pruebas](../tests/test_audit.py)).

| Hecho | Cuándo |
|---|---|
| `provider.create`, `provider.update`, `alias.create`, `alias.update` | Cambia de verdad: repetir `apply` no deja rastro. De un alias, la revisión que publica y sus destinos |
| `alias.use` | Un alias pasa a otra revisión que ya existía |
| `credential.set` | Se guarda una credencial. No dice cuál |
| `api_key.create`, `api_key.revoke` | Con su parte pública |
| `admin_token.create`, `admin_token.revoke` | Un token de la API de administración, con su parte pública y la cuenta. Son de la instancia: no salen en la auditoría de una organización |
| `setup_code.issue`, `owner.create`, `owner.recover` | Con el identificador del propietario, no su correo |
| `master_key.create`, `master_key.rotate`, `master_key.retire` | Con el identificador de la clave maestra |
| `backup.restore` | Se restaura una copia. Con el identificador de la clave maestra que la abre |

- **En la misma transacción que el cambio:** si no se puede anotar, no se cambia. El archivo de la clave maestra no es parte de la base: un corte justo al cambiarlo puede dejarlo sin su hecho.
- **Solo se añade.** KronLLM no cambia ni borra un hecho; quien administra la base, sí podría.
- **`actor`** es `terminal`, `setup_code`, `console`, `api` o, si nadie lo dijo, `unknown`. Con `console` y `api`, `details.by` es el identificador de la cuenta. Quien ejecuta órdenes en el servidor no se identifica como persona.
- **No caduca** todavía, y cambiar la base a mano no deja rastro.

### Consumo

Cada petición de chat o embeddings que llega a un alias deja una fila: alias, clave, proveedor, modelo, tokens, tiempo y resultado. Nunca el contenido ([código](../usage/services.py), [pruebas](../tests/test_usage.py)).

| Orden | Enseña |
|---|---|
| `kronllm usage` | Peticiones, fallidas, tokens, tiempo medio, peticiones sin precio y costo por moneda, por alias, de 30 días |
| `kronllm usage --by key`, `--by provider` | Lo mismo por clave, o por proveedor y modelo |
| `kronllm usage --days 7 --json` | Otro plazo, y para un programa |
| `kronllm usage --each` | Cada petición, una por línea en JSON, con el `request_id` de su respuesta |

- **Los tokens los dice el proveedor,** nunca la petición. Los que faltan son desconocidos, no cero: la columna `sin dato` cuenta en cuántas peticiones, y la suma no las incluye. Pasa si la petición falla, se corta o el proveedor no los informa.
- **«Fallidas»** incluye las que abandonó la aplicación.
- **No se cuentan** las que no llegan a un alias: sin clave, con un modelo desconocido o mal escritas. Están en el [registro](#registros).
- **`first_ms`** es lo que tarda en empezar un stream; `duration_ms`, todo.
- **`attempts`** cuenta los envíos al proveedor, con reintentos y otros destinos; `provider` y `model` son los del último. Cero si no se llegó a enviar; vacío en las de antes de contarlos.
- **Se escribe por lotes cada segundo** ([ADR-03](#adr-03)). Al apagar se guarda lo pendiente, con 5 segundos de margen; lo que no quepa se dice en el registro. Si el proceso muere de golpe se pierde lo último, un segundo más o menos.
- **Sin costo** ni caducidad todavía.

### Retención

El `worker` borra cada hora lo que ha pasado su plazo ([código](../usage/retention.py), [pruebas](../tests/test_retention.py)). Por partes, para no bloquear la base.

| Dato | Se guarda |
|---|---|
| Registro de cada petición | `KRONLLM_KEEP_REQUESTS_DAYS`, 90 días si no se dice |
| Avisos de consumo enviados o agotados | Lo mismo; uno pendiente se queda |
| Sesiones de la consola caducadas | Nada |
| Contadores de intentos caducados | Nada |
| Auditoría | Siempre: es la prueba de quién cambió qué (A-18). `kronllm audit` la exporta |

- **Contenido de las peticiones:** no se guarda, así que no hay nada que borrar (ADR-12).
- **Una copia** conserva lo que había al hacerla: su plazo lo decide quien la guarda.

### Métricas

`/metrics` habla el formato de texto de Prometheus ([código](../gateway/metrics.py), [pruebas](../tests/test_metrics.py)). Solo existe si `KRONLLM_METRICS_TOKEN_FILE` apunta a un archivo con un token, y pide ese token en `Authorization: Bearer`: en Prometheus, `authorization.credentials_file`. Sin token, o con otro, 401 `invalid_metrics_token`; una clave de aplicación no sirve.

| Métrica | Etiquetas |
|---|---|
| `kronllm_http_requests_total` | `route` (la plantilla, o `other`) y `status` |
| `kronllm_requests_total` | `kind`, `alias`, `provider`, `model`, `status` y `code` |
| `kronllm_attempts_total`, `kronllm_tokens_total` | Las mismas sin estado; los tokens, con `direction` `input` u `output` |
| `kronllm_request_duration_seconds`, `kronllm_first_token_seconds` | `kind` y `alias`; histogramas de 0,05 a 120 segundos |
| `kronllm_usage_pending` | Ninguna: peticiones cuyo consumo espera a la base |

- **Etiquetas acotadas:** las decide quien administra o el código. Nunca clave, usuario, organización, petición ni contenido.
- **Cada proceso cuenta lo suyo** desde que arranca. Con `--role gateway` y `--role worker`, solo los procesos `gateway` atienden peticiones y tienen algo que contar.
- **Sin dependencias nuevas:** el formato se escribe a mano. Los tokens que el proveedor no dio no se cuentan.
- **Una lectura que va bien no deja línea** en el registro, como las sondas.

### Trazas

Con `KRONLLM_OTLP_ENDPOINT`, cada petición es un tramo de OpenTelemetry enviado en OTLP/HTTP con JSON ([código](../gateway/tracing.py), [pruebas](../tests/test_tracing.py)). Usa `opentelemetry-api` y `opentelemetry-sdk`, sin los exportadores oficiales: el envío pasa por la [salida de red](#salida-de-red) como el de un proveedor.

- **Un tramo por petición,** hijo del `traceparent` que mande la aplicación. Lleva la ruta, el estado, el código de error y, si llegó a un alias, alias, proveedor, modelo, intentos y tokens. Cada intento y cada fallo son eventos del tramo.
- **Sin contenido:** nunca clave, usuario, organización ni mensajes. Solo se leen `traceparent` y `tracestate` de la petición.
- **Hacia el proveedor no se propaga `traceparent`:** diría a un tercero cómo se organizan tus servicios.
- **Un colector caído no frena nada.** Los tramos esperan en una cola de 2048 y se envían por lotes en otro hilo, una vez, con 2 segundos para conectar y 5 para responder. Lo que no cabe o no llega se pierde, y el registro lo avisa una vez por minuto como mucho.
- **El colector puede estar en la red propia y sin TLS:** quien instala lo elige, como un proveedor de `KRONLLM_PRIVATE_PROVIDERS`. Solo esa dirección.
- **Lo que falta:** cabeceras de autenticación para un colector externo y muestreo configurable. Hoy se guarda todo lo que la aplicación no marca como descartado.

Formato comprobado el 2026-12-30 en la [especificación de OTLP](https://opentelemetry.io/docs/specs/otlp/) y la del [exportador](https://opentelemetry.io/docs/specs/otel/protocol/exporter/).

## Imagen y despliegue

Un contenedor y un volumen, en `127.0.0.1:8070`. Con más de un proceso que escriba, PostgreSQL. Fuera del propio equipo, un proxy con TLS.

[`compose.yaml`](../compose.yaml) es eso ([pruebas](../tests/test_compose.py)):

- **Arranca con `serve --migrate`:** prepara la base y la clave maestra en un volumen vacío, y las pone al día con cada versión. Desde un volumen vacío y con la imagen construida, está listo en unos segundos; la CI lo mide en cada cambio y lo apunta en su resumen.
- **La sonda es `kronllm health`,** que pregunta a `/health/ready` en el propio contenedor. Solo a `127.0.0.1`: va por la [salida de red](#salida-de-red) como todo, y nadie elige adónde.
- **El volumen `datos`** se monta en `/data`, que en la imagen es de `kronllm` y solo suyo; un volumen nuevo hereda eso. `kronllm/`, con `kronllm.toml` y las credenciales, se monta en `/config` y solo se lee.
- **Como la imagen,** sin escritura fuera del volumen, sin capacidades y sin privilegios nuevos.
- **`host.docker.internal:11434`,** el Ollama del propio equipo, es lo único autorizado en la red propia si no se dice otra cosa.
- **Comprobado** en Linux, `amd64` y `arm64`, en la CI. En Windows y macOS, todavía no.

La imagen sigue la de KronIAM: multietapa, bases fijadas por digest, usuario sin privilegios, `--read-only`, `amd64` y `arm64` probadas por separado, SBOM y procedencia firmada. Un proxy delante **no debe acumular** la respuesta, o romperá el streaming.

### Publicar

Como en KronIAM: se publica la imagen que probó la CI, sin construir otra ([guion](../deploy/publish_image.py), [pruebas](../tests/test_publish.py)). Cada trabajo `image` de la CI guarda la suya, con su SBOM, durante 30 días.

- **Solo a mano y desde `main`:** el flujo [Publicar la imagen](../.github/workflows/publish.yml) lo lanza el propietario, eligiendo registro (`docker.io` o `ghcr.io`) y etiqueta. Lanzarlo es su autorización. `estable` publica la versión de `pyproject.toml`, que no se podrá cambiar.
- **Comprueba antes** que la ejecución de CI de ese commit pasó entera, y que cada imagen es de su arquitectura, de esa versión y de ese commit. Firma la procedencia con la identidad del flujo.
- **La ficha de Docker Hub** sale de [dockerhub.md](dockerhub.md) con el flujo [Ficha de Docker Hub](../.github/workflows/dockerhub.yml), también a mano ([guion](../deploy/update_dockerhub.py)).
- **Para los dos hace falta** el secreto `DOCKERHUB_TOKEN`, un token personal de Docker Hub con permiso «Read, Write, Delete», en el entorno `docker-hub` de GitHub.

El puerto 8070 evita los que ya usan KronIAM y KronFlow (8000 a 8002, 8080, 8081 y 8090).

## Decisiones

Por qué es así. Una decisión sin código todavía se puede cambiar: hazlo aquí, con el motivo. **Revisar si** dice qué hecho obligaría a reabrirla. Lo que falta decidir está en el [roadmap](../ROADMAP.md#pendientes-del-propietario). Las decisiones 20 a 23, para después de la 1.0, están en la historia de Git.

### ADR-01

**Monolito modular en una imagen, con papeles de proceso.**

- **Porque** la promesa es instalar con un contenedor. Los papeles `gateway`, `console` y `worker` dan el aislamiento de una separación en servicios sin su red, sus contratos internos ni sus despliegues.
- **Descartado:** microservicios; una consola en otra imagen.
- **Coste:** en `all`, una consulta pesada de la consola compite con las peticiones. Por eso producción separa papeles.
- **Revisar si** una medición muestra que los planos necesitan lenguajes o ritmos de publicación distintos.

### ADR-02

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

### ADR-03

**SQLite para probar, PostgreSQL en producción.** PostgreSQL es obligatorio con más de un proceso que escriba.

- **Porque** elimina el segundo contenedor en la primera prueba, igual que en KronIAM.
- **Coste:** la suite corre en los dos motores. Ninguna regla de seguridad depende de funciones de PostgreSQL.
- **Límite:** SQLite admite una escritura a la vez. El consumo se escribe por lotes; las reservas de presupuesto, no.

### ADR-04

**Redis o Valkey solo con varias réplicas de `gateway`.** Con una, límites y cortes viven en memoria; con varias, en Valkey ([réplicas](#réplicas)). Los presupuestos, siempre en la base.

- **Porque** un solo proceso no necesita compartir nada. Obligar a instalarlo duplica los servicios de quien empieza.
- **Consecuencia:** arrancar una segunda réplica sin él **falla con una explicación**. No se aplican límites multiplicados en silencio.
- **Los presupuestos siempre van a la base:** son dinero y deben sobrevivir a un reinicio.
- **Su cliente no pasa por la salida protegida** de los proveedores: la dirección la elige quien instala, como la de la base, no una petición. Solo [core/valkey.py](../core/valkey.py) lo importa.

### ADR-05

**Adaptadores propios sobre `httpcore2`. Ni LiteLLM ni los SDK de los proveedores.**

- **Porque** el adaptador es el producto: decide qué se pierde al traducir. KronCode llegó a lo mismo por tamaño y auditoría. LiteLLM trae 27 dependencias directas y en 2026 sufrió dos versiones maliciosas en PyPI y una [inyección SQL sin autenticar](https://github.com/BerriAI/litellm/security/advisories/GHSA-r75f-5x8p-qvmc).
- **`httpcore2` y no `httpx`,** como decía esta decisión hasta el 2026-12-26. Es la capa de conexiones de [`httpx2`](https://github.com/pydantic/httpx2), la continuación de `httpx` que mantiene Pydantic. Permite comprobar la IP al abrir la conexión por una interfaz pública, y conserva el nombre en la URL: cambiarlo por la IP haría que dos servidores con la misma compartieran una conexión validada para uno solo. Solo la usa [core/net.py](../core/net.py).
- **Coste de bajar un nivel:** las cabeceras y los errores los escribe KronLLM. Arrastra `anyio`, `h11`, `idna` y `truststore`; esta última no se usa.
- **Descartados los SDK:** cada uno trae sus reintentos, tiempos y cliente HTTP, que chocarían con los nuestros y ocultarían intentos cobrados.
- **Coste:** hay que seguir los cambios de cada proveedor. Lo acotan los perfiles, las pruebas de contrato con respuestas grabadas y una ejecución periódica contra las API reales.
- **Excepción:** firmas y tokens (SigV4, cuentas de servicio) usan la biblioteca oficial del proveedor. Criptografía propia, no.
- **Revisar si** mantener un adaptador cuesta más que todos los demás juntos.

### ADR-06

**Modelo canónico propio, por bloques de contenido, con extensiones opacas.** Ni Chat Completions ni Responses son el formato interno.

- **Porque** Chat Completions no expresa razonamiento firmado, citas ni puntos de caché. Con herramientas, Anthropic exige devolver los bloques de razonamiento intactos: perderlos rompe la conversación.
- **Cómo:** mensajes formados por bloques tipados (texto, imagen, audio, llamada, resultado, razonamiento). Lo que solo entiende un proveedor viaja en `extensions["<origen>"]`, sin interpretar, y solo vuelve a ese origen. Cada adaptador toma de ahí una **lista cerrada** de claves: el dato pasa por manos del cliente y no debe colar campos en la petición ([ADR-19](#adr-19)).
- **En la API compatible**, van en un campo adicional del mensaje, `kronllm`, con una huella del texto visible: si la aplicación editó el mensaje, se descartan y se avisa. El SDK de OpenAI para Python lo devuelve intacto ([prueba](../tests/test_contract.py)); los de otros lenguajes, sin probar. Un cliente que no lo devuelva sigue funcionando, sin ese razonamiento.
- **Descartado:** Responses como formato interno: aún es una especificación joven y muchos proveedores solo ofrecen su variante sin estado.
- **Validado en T0-06, en parte:** [tabla de pérdidas](#modelo-canónico), con ejemplos publicados por los proveedores y los tipos de sus SDK. **Ningún modelo real ha aceptado aún una firma devuelta**: faltan cuentas de prueba (P-04).
- **Cambiar de proveedor a mitad de un turno con herramientas** funciona, pero el modelo nuevo no ve el razonamiento anterior. Gemini exige una firma y se le envía la que Google documenta para historiales ajenos, y que desaconseja salvo necesidad.
- **Elección para Gemini:** `generateContent` y `streamGenerateContent` en v1beta. La API Interactions es la recomendada por Google, pero su historial por pasos y estado opcional exigirían otra traducción y pruebas de continuidad. El protocolo sin estado ya está probado contra ejemplos y el SDK, conserva las firmas y no introduce sesiones remotas. Revisar si Google anuncia retirada o el modelo elegido no lo admite. Interactions queda fuera de este adaptador; no se afirma validación con una cuenta real (P-04).

### ADR-07

**`/v1` compatible con OpenAI para las aplicaciones; `/api/v1` para administrar.**

- **Porque** es lo que ya hablan los SDK, los frameworks y los proyectos Kron: no hay que aprender nada nuevo ni instalar una biblioteca propia.
- **Una clave de aplicación nunca abre `/api/v1`**, aunque su dueño sea administrador: allí se entra con un token de administración de una persona, de otra familia (`klat_`).
- **Aplazada** la API nativa, que diría ruta y costo: después de la 1.0, si alguien la pide.

### ADR-08

**Capacidades por modelo, con procedencia, y nada descartado en silencio.** Detalle en [arquitectura](#capacidades).

- **Porque** los proveedores ignoran campos sin avisar, y dentro de uno mismo unos modelos rechazan lo que otros aceptan.
- **Lo desconocido no se supone:** no aparece como admitido, y se envía para que decida el proveedor. El catálogo (T2-09) cubre los modelos más usados de los proveedores externos; un modelo local nuevo sigue desconocido hasta que haya comprobación, porque suponerle que no admite herramientas dejaría sin ellas a todo alias sin declarar.
- **Descartado:** preguntar al proveedor en cada arranque; copiar el catálogo de otro proyecto sin fecha ni origen.

### ADR-09

**Solo se reintenta lo que con seguridad no se cobró; lo dudoso se declara.** Tabla en [arquitectura](#qué-se-reintenta).

- **Porque** repetir tras un tiempo agotado puede pagar dos veces la misma respuesta.
- **Un solo sitio reintenta:** el núcleo. Los adaptadores no.
- **Coste:** más errores visibles con proveedores lentos. El alias puede aceptarlo con un ajuste explícito.
- **Un corte se dice dentro del stream.** El SDK de OpenAI da por buena una respuesta que termina sin `finish_reason` ([prueba](../tests/test_contract.py)): cerrar la conexión sin más escondería el fallo.

### ADR-10

**Un modelo local nunca pasa a uno externo sin decirlo.**

- **Porque** quien elige un modelo local suele hacerlo para que sus datos no salgan. KronCode ya lo prohíbe por contrato.
- **Cómo:** `local` o `external` es un dato obligatorio del despliegue. Un alias que mezcle los dos exige activar «puede salir», y la consola lo muestra siempre.
- `local` lo declara quien administra: KronLLM no puede saber qué hay detrás de una dirección privada.
- **Hecho** con un destino por alias: la frontera va en el proveedor, y una clave `--local` solo llega a los `local` ([código](../access/keys.py), [pruebas](../tests/test_keys.py)). Un alias puede mezclar destinos locales y externos solo con `allow_external = true`, y una clave `--local` sigue llegando solo a los locales.

### ADR-11

**Presupuestos con reserva previa y costo con procedencia.** Detalle en [arquitectura](#costos-y-presupuestos).

- **Porque** comprobar el gasto después deja que cien peticiones simultáneas lo superen todas.
- **Coste:** una escritura por petición con presupuesto, y reservas mayores que el gasto final. Sin `max_tokens` se reserva el máximo configurado del alias.
- **Límite declarado:** es un control, no una factura. La factura es la del proveedor.

### ADR-12

**Los prompts y las respuestas no se guardan salvo que un proyecto lo active.**

- **Porque** es el dato más sensible y casi nadie lo necesita para operar.
- **Al activarlo:** plazo de retención obligatorio, cifrado, permiso propio para leerlo y auditoría de cada lectura. Nunca en registros ni trazas.
- **Consecuencia:** sin él no hay repetición de respuestas ni datasets a partir de tráfico real.

### ADR-13

**Credenciales cifradas con AES-256-GCM y clave maestra fuera de la base; claves de API solo como hash.**

- **Cifrado** con `cryptography`, clave por propósito derivada con HKDF y contexto autenticado: tabla, fila, campo y organización. Un cifrado copiado a otra fila no se abre. En una credencial, el campo es la dirección del proveedor: cambiarla en la base tampoco sirve para enviarla a otro servidor.
- **Claves de API:** SHA-256. Basta porque las genera KronLLM con al menos 256 bits aleatorios; un hash lento añadiría latencia sin proteger más.
- **La clave maestra** nace en el volumen, al instalar, o se monta como secreto. Nunca se crea otra al no encontrarla. Se puede rotar. Sin ella, una copia de la base no revela credenciales y **tampoco se recupera**: la guía de copia lo dice primero.
- **Gestores externos** (Vault y los de cada nube): después de la 1.0, tras la misma interfaz.

### ADR-14

**Organización y proyecto por defecto desde la primera migración**, con clave no nula.

- **Porque** añadir el aislamiento después reescribe todas las tablas y deja consultas sin filtrar.
- La consola no los enseña mientras solo exista uno de cada.
- **Descartado:** una base o un esquema por cliente.

### ADR-15

**Una cuenta local para arrancar; OpenID Connect para los equipos.** KronIAM es la opción recomendada, no un requisito.

- **Porque** segundo factor, passkeys, invitaciones y recuperación ya están en KronIAM. Repetirlos aquí crearía un segundo sistema de identidad.
- **Consecuencia:** sin OIDC no hay segundo factor. La consola lo advierte y la guía de producción exige OIDC o red privada.
- **El propietario local permanece** como acceso de emergencia si cae el proveedor de identidad.
- **La contraseña se guarda con scrypt**, el de Django: N=2¹⁴, r=8, p=5, una de las opciones de [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html), leída el 2026-12-23. Argon2id es su primera elección, pero añade una dependencia para proteger una sola cuenta. Si se cambia, Django recalcula la huella al entrar.
- **Se usa `django.contrib.auth`** para sesión y contraseñas. Trae tablas de permisos y grupos que quedan vacías de uso: aquí los permisos los decide `access`.
- **Descartado:** depender de KronIAM para arrancar; importar su código como biblioteca.

### ADR-16

**Tareas en la base, con un papel `worker`. Sin Celery.**

- **Porque** lo periódico (retención, caducidad de reservas, sondas, alertas) es poco y tolera segundos. LiteLLM documenta el problema contrario: cada proceso registraba sus propias tareas.
- **Cómo:** una fila con arrendamiento elige un solo `worker` activo. Los trabajos se toman con bloqueo de fila y son idempotentes.
- **Revisar si** los trabajos por lotes, después de la 1.0, superan lo que PostgreSQL maneja con holgura, medido.

### ADR-17

**KronDesignSystem como copia local detrás de piezas propias**, igual que KronIAM: versión exacta con hash, sin CDN, Node ni npm en la imagen.

- **Coste:** es una versión alfa y no tiene gráficas. Las de la consola serán SVG generado en el servidor, con tabla equivalente.
- **Sin SPA.** El playground necesita JavaScript para el streaming; el resto de la consola funciona sin él.

### ADR-18

**Apache-2.0, con la marca fuera de la licencia.** Por confirmar (P-01).

- **Porque** es la de KronIAM, KronFlow y Agnara, y concede patentes de forma expresa, útil en infraestructura que otros integran. KronDocs, KronPlan y KronDesignSystem usan MIT, compatible.
- **Sin funciones de pago** escondidas en el código: seguridad, permisos y auditoría no se reservan.

### ADR-19

**La petición no elige destino, credencial ni política. No hay passthrough genérico.**

- **Porque** es el patrón que más se repite en los [avisos de LiteLLM](https://github.com/BerriAI/litellm/security/advisories): una URL, una credencial o un ajuste interno aceptados en el cuerpo.
- **Consecuencia:** un campo desconocido en `/v1` se rechaza o se ignora con aviso; nunca llega a configuración interna.
- **Coste:** una función nueva de un proveedor no se puede usar hasta que su adaptador la admita.

### ADR-24

**Se instala sin pantalla: un archivo y la terminal. La consola viene después.**

- **Porque** quien integra KronLLM suele ser un agente, y un asistente en el navegador lo deja parado. Una persona también gana: el archivo se revisa y se guarda con el proyecto.
- **Cómo:** `kronllm.toml` declara proveedores y alias; `kronllm apply` lo aplica, y repetirlo no cambia nada. `kronllm keys create` escribe la clave, y solo la clave, para guardarla sin enseñarla.
- **El archivo nunca contiene una credencial,** solo la ruta donde está. Así puede ir al repositorio.
- **Todo o nada,** en una transacción. Lo que el archivo no nombra no se borra: `apply` lo dice, porque un alias olvidado sigue respondiendo.
- **`apply` no llama al proveedor;** lo hace `kronllm doctor`, que solo pide la lista de modelos. Así se puede instalar sin red.
- **Quién puede:** quien ejecuta órdenes en el servidor, como en `create-owner`. No hace falta propietario hasta que exista la consola.
- **Sin propietario también hay algo que perder:** `migrate` no repone una clave maestra perdida si ya hay credenciales ([prueba](../tests/test_catalog.py)).
- **TOML** porque lo lee la biblioteca estándar de Python; YAML añadiría una dependencia.
- **Coste:** hay dos formas de cambiar lo mismo. Usan los mismos servicios, y la consola enseñará qué viene del archivo.
- **Decidido** el 2026-12-26. Antes, la 0.1 exigía la consola.

### ADR-25

**Tres roles fijos por organización, y un propietario de la instancia aparte.**

- **Porque** una tabla corta se revisa de un vistazo y se prueba entera: cada combinación de quién concede, qué rol y qué rol había ([pruebas](../tests/test_permissions.py)).
- **El propietario no es un rol** para que ningún camino de organización, ni un proveedor de identidad, pueda llegar a él (A-12).
- **Descartado:** roles a medida y permisos por proyecto. Se reabre si un proyecto necesita los suyos.
- **Decidido** el 2026-12-29 por el agente, a falta de que Bastian lo revise: cambiarlo antes de que haya consola cuesta poco.

### Hechos de los proveedores

Leídos en su documentación el 2026-12-23, salvo que se diga otra fecha. Compruébalos otra vez antes de programar contra ellos.

| Hecho | Consecuencia | Fuente |
|---|---|---|
| Anthropic declara que su capa compatible con OpenAI es para probar, no para producción. Ignora `reasoning_effort`, `seed` y `strict` | Adaptador nativo | [compatibilidad](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk) |
| Su API `2026-10-21` retira `temperature`, `top_p` y `top_k`: enviarlos es un 400 (comprobado otra vez el 2026-12-29) | El adaptador declara la pérdida | [versiones](https://platform.claude.com/docs/en/api/versioning), [cambios](https://platform.claude.com/docs/en/api/migration-2026-10-21) |
| La clave va en `Authorization: Bearer`; `x-api-key` queda como alternativa antigua. `anthropic-version` es obligatoria. `GET /v1/models` da 20 por página salvo `limit`, hasta 1000 (2026-12-29) | Cabeceras del adaptador; la prueba de conexión pide 1000 | [API](https://platform.claude.com/docs/en/api/overview), [modelos](https://platform.claude.com/docs/en/api/models/list) |
| Con herramientas, el razonamiento debe volver exactamente como llegó | Bloques opacos en el canónico | [errores](https://platform.claude.com/docs/en/api/errors) |
| Ese razonamiento está ligado a la cuenta y a lo que lo precede | Una conversación conserva su destino; nada reescribe el historial | [razonamiento conservado](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking) |
| Mientras razona en silencio llegan eventos sin texto; descartarlos provoca tiempos agotados | Se reenvían como actividad | [bloques](https://platform.claude.com/docs/en/build-with-claude/thinking/reference/blocks) |
| Un 429 puede ser momentáneo o un tope de gasto. Un stream puede fallar después de un 200 | Se clasifica el error, no su número | [errores](https://platform.claude.com/docs/en/api/errors) |
| Gemini 3 y 4 dan 400 si falta la firma de una llamada del turno en curso. Google llama *legacy* a `generateContent` | Firmas en su bloque exacto; se usa generateContent (ADR-06) | [firmas](https://ai.google.dev/gemini-api/docs/thought-signatures?generate-content=true), [índice](https://aistudio.google.com/llms.txt) |
| DeepSeek devuelve el razonamiento en `reasoning_content`; vLLM lo renombró a `reasoning` | El nombre del campo es un dato del perfil | [DeepSeek](https://api-docs.deepseek.com/guides/thinking_mode), [vLLM](https://github.com/vllm-project/vllm/blob/main/docs/features/reasoning_outputs.md) |
| La caché es automática en OpenAI y Gemini; en Anthropic hay que pedirla, y escribirla cuesta más que no usarla | Apagada por defecto donde hay que pedirla. El precio distingue lectura y escritura | [OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching), [Gemini](https://ai.google.dev/gemini-api/docs/caching), [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Azure OpenAI, con su API v1, va en `{recurso}/openai/v1` sin `api-version`, acepta la clave en `authorization` y se pide por despliegue; `/models` lista modelos, no despliegues (2026-12-29) | Perfil `azure-openai`; `doctor` no compara el alias con esa lista | [versiones](https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle), [esquema](https://github.com/Azure/azure-rest-api-specs/blob/main/specification/ai/data-plane/OpenAI.v1/azure-v1-v1-generated.json) |
| Mistral usa `max_tokens`, `random_seed` y, en embeddings, `output_dimension`. No documenta `stream_options`, y cada fragmento puede traer `usage`. Su razonamiento va dentro del contenido (2026-12-29) | Nombres del perfil `mistral`; no se le envía `stream_options`; sin razonamiento visible | [chat](https://docs.mistral.ai/api/endpoint/chat), [embeddings](https://docs.mistral.ai/api/endpoint/embeddings) |
| DeepSeek usa `max_tokens`, solo admite `json_object` y no tiene embeddings. Con herramientas hay que devolverle `reasoning_content` en lo siguiente que se envíe (2026-12-29) | Un esquema se rechaza antes de enviar; el razonamiento vuelve solo a DeepSeek | [chat](https://api-docs.deepseek.com/api/create-chat-completion), [razonamiento](https://api-docs.deepseek.com/guides/thinking_mode), [errores](https://api-docs.deepseek.com/quick_start/error_codes) |
| Hugging Face va en `router.huggingface.co/v1`; el modelo puede llevar `:proveedor`, y su lista, `/v1/models`, no lo lleva. Usa `max_tokens` (2026-12-29) | `doctor` compara el modelo sin lo que sigue a `:` | [chat](https://huggingface.co/docs/inference-providers/tasks/chat-completion), [modelos](https://huggingface.co/docs/inference-providers/hub-api) |
| vLLM acepta `max_completion_tokens`, devuelve y recibe `reasoning` y pide la clave como Bearer solo si se arrancó con `--api-key` (2026-12-29) | Perfil `vllm` sin credencial obligatoria | [razonamiento](https://github.com/vllm-project/vllm/blob/main/docs/features/reasoning_outputs.md), [servidor](https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/) |
| LM Studio documenta `max_tokens` y no pide clave salvo que se active, como Bearer (2026-12-29) | Perfil `lmstudio` sin credencial obligatoria | [compatibilidad](https://lmstudio.ai/docs/developer/openai-compat/chat-completions), [autenticación](https://lmstudio.ai/docs/developer/core/authentication) |
| Ollama ofrece un subconjunto de la API de OpenAI | Primer proveedor: se prueba sin cuenta ni gasto | [compatibilidad](https://docs.ollama.com/api/openai-compatibility) |
| Ollama ignora `tool_choice`, `parallel_tool_calls`, `strict` y las imágenes por dirección, sin avisar (2026-12-27) | Se declara antes de enviar | [campos que lee](https://github.com/ollama/ollama/blob/main/openai/openai.go) |
| En OpenAI, un 429 con `credit_balance_exhausted` o `…_spend_limit_exceeded` no se arregla esperando (2026-12-27) | Se clasifica aparte de un 429 momentáneo | [errores](https://platform.openai.com/docs/guides/error-codes) |
