# Integrar KronLLM en un proyecto

Manual para el agente, o la persona, que conecta **otro** proyecto a KronLLM. Para cambiar KronLLM, lee [AGENTS.md](../AGENTS.md).

> **Este manual es el de la 0.1, y funciona desde el repositorio.** La imagen `0.0.0`, si es la que hay, solo responde a `--version` y `--help`. Con el código clonado puedes [ponerlo en marcha](#1-poner-en-marcha-kronllm) con Docker Compose, para desarrollar. Se ha probado con proveedores **simulados**, todavía con ninguno real: díselo al usuario, y no lo uses en producción, que llega con la [etapa 5](../ROADMAP.md#e5-producción).

## 0. Comprobar qué hay

```bash
docker run --rm blandskron/kronllm:latest --version
```

| Responde | Qué hacer |
|---|---|
| `kronllm 0.0.0` o `kronllm 0.1.0` | Usa el repositorio, como dice el paso 1. Si no puedes clonarlo, haz solo el paso 2, contra Ollama o el proveedor que ya use el proyecto |
| `0.2.0` o posterior | Este manual se ha quedado antiguo: usa el de esa versión, que escribe `docker run --rm blandskron/kronllm:<versión> guide`, y su Compose, con `guide --compose` |

## 1. Poner en marcha KronLLM

Hacen falta el repositorio clonado y Docker con Compose. Ejecuta todo desde la carpeta de KronLLM. Sin Docker, mira [más abajo](#sin-docker).

Cada orden de este paso, salvo las de [Sin Docker](#sin-docker), se ejecuta tal cual en la CI contra la imagen ([prueba](../tests/test_manual.py)), con este mismo `kronllm.toml` y sin llegar a ningún proveedor.

**Con navegador,** una persona puede hacer lo mismo en la consola, en `http://127.0.0.1:8070/` del mismo puerto, con el código que da `kronllm setup-code`. Este paso es el de un agente: todo por archivo y terminal.

**Escribe `kronllm/kronllm.toml`,** en una carpeta `kronllm` dentro del repositorio, que Git ignora. Dice los proveedores y los alias; un alias es el nombre que usará la aplicación como modelo:

```toml
[providers.nube]
kind = "groq"
credential_file = "groq"   # el archivo kronllm/groq contiene la clave; este, nunca

[providers.casa]
kind = "ollama"
base_url = "http://host.docker.internal:11434/v1"
boundary = "local"   # lo que se le envía no sale de tu red

[aliases.asistente]
provider = "casa"
model = "llama3.2"
```

| Campo | Qué es |
|---|---|
| `kind` | Con credencial: `openai`, `groq`, `anthropic`, `gemini`, `mistral`, `deepseek`, `huggingface` y `azure-openai`. Sin ella, en tu red: `ollama`, `vllm`, `lmstudio` y `openai-compatible` |
| `base_url` | Obligatoria en `azure-openai` (`https://TU-RECURSO.openai.azure.com/openai/v1`) y en los de tu red. Suele acabar en `/v1`. Dentro del contenedor, `localhost` es el propio contenedor: tu equipo es `host.docker.internal` |
| `credential_file` | Obligatorio en los que van con credencial; en vLLM y LM Studio, solo si les pusiste clave. Un archivo en UTF-8 con la clave y nada más; si la ruta es relativa, cuenta desde `kronllm.toml` |
| `boundary` | `local` si lo que se le envía no sale de tu red, o `external`, que es lo que vale si no se dice. Lo declaras tú: KronLLM no puede comprobarlo. Ollama también ejecuta modelos en su nube: con `local`, usa solo modelos descargados |
| `provider`, `model` | El nombre de un proveedor de este archivo y el modelo como lo llama él |
| `tools`, `images`, `json_schema`, `temperature` | Opcionales en un alias, `true` o `false`: si ese modelo admite herramientas, imágenes, un esquema para la respuesta y `temperature` con `top_p`. Sin decirlo, se envía y decide el proveedor. Con `false`, los tres primeros dan 400 `unsupported_capability` sin llegar al proveedor, y `temperature` y `top_p` se omiten y se avisa |
| `destinations`, `allow_external` | En vez de `provider` y `model`, varios destinos: `destinations = [{ provider = "casa", model = "llama3.2" }, { provider = "nube", model = "llama-3.3-70b", priority = 2 }]`. Va primero el de menor `priority` y, entre iguales, al azar según `weight`. Las capacidades van dentro de cada destino. Si mezcla locales y externos, hace falta `allow_external = true`. [Más](arquitectura.md#alias-y-sus-revisiones) |
| `per_minute`, `at_once` | Opcionales en un alias o en cada destino: cuántas peticiones por minuto y cuántas a la vez se le envían, como mucho. Si van al límite, se usa el siguiente destino; si no queda, 429 `rate_limited` con `retry-after` |
| `retry_uncertain` | Opcional en un alias, `true` o `false`. Si un destino falla después de recibir la petición, y pudo cobrarla, con `true` se prueba el siguiente. Sin decirlo, no: podría pagarse dos veces. [Qué se reintenta](arquitectura.md#qué-se-reintenta) |
| `[[prices]]` | Opcional: el precio de un modelo, para que `kronllm usage` diga lo que cuesta. Cada uno con `provider`, `model`, `currency`, `input` y `output` por millón de tokens entre comillas, `source` y `since`. [Más](arquitectura.md#costos-y-presupuestos) |
| `context_window`, `max_output_tokens` | Opcionales en un alias, en tokens. Lo que con seguridad no cabe da 400 `context_length_exceeded` sin llegar al proveedor. KronLLM no recorta ni resume |

- **Gemini nativo:** usa `kind = "gemini"` y `credential_file = "gemini"` (archivo con la clave de Google AI Studio). La dirección por defecto es `https://generativelanguage.googleapis.com/v1beta`; el modelo del alias es el de la lista de Gemini, con o sin `models/`. Para embeddings, elige un modelo de embeddings; admite `dimensions` por el protocolo nativo y el cliente puede pedir vectores en base64. Chat, streaming, herramientas y embeddings están probados con un proveedor simulado; no con una cuenta real. No utiliza Interactions ni ejecuta herramientas.
- **La clave la guarda el usuario en ese archivo.** No se la pidas en la conversación.
- Un nombre con punto va entre comillas: `[aliases."gpt-4.1"]`.

**Ejecuta,** en este orden:

```bash
docker compose up -d --wait                                  # la primera vez construye la imagen
docker compose exec -T kronllm kronllm apply                 # lee kronllm/kronllm.toml
docker compose exec -T kronllm kronllm keys create app > kronllm/clave   # solo la clave
docker compose exec -T kronllm kronllm doctor --json         # qué falla y cómo arreglarlo
```

Atiende en `http://localhost:8070/v1`, solo desde este equipo. Un contenedor y un volumen, `datos`, con la base y la clave maestra; prepararlos y ponerlos al día lo hace el propio arranque.

- **Si algo falla, ejecuta `doctor`** y haz lo que diga `fix`. `"ok": true` significa que una aplicación con clave puede recibir respuesta. [Todos los códigos](arquitectura.md#diagnóstico).
- **Para cambiar algo,** edita el archivo y repite `apply`. No hay que reiniciar. Repetirlo sin cambios no hace nada.
- **Quitar algo del archivo no lo borra:** `apply` avisa de lo que sigue registrado.
- La clave que escribe `keys create` va en `LLM_API_KEY`. En Windows PowerShell 5.1, `>` escribe en UTF-16; usa `| Out-File -Encoding ascii kronllm/clave`.
- **Ollama en tu equipo** ya está autorizado, en `host.docker.internal:11434`. En Linux, Ollama solo escucha en el propio equipo y el contenedor no llega: arráncalo con `OLLAMA_HOST=0.0.0.0` y cierra el puerto 11434 a la red. Otros servidores de tu red se autorizan así, y entonces Ollama solo si lo repites: `KRONLLM_PRIVATE_PROVIDERS=host.docker.internal:11434,10.0.0.5:8000 docker compose up -d --wait`.
- **En Linux, el contenedor lee `kronllm/` como el usuario 10001,** que no es el tuyo. Antes de `apply`: `setfacl -R -m u:10001:rX kronllm`. Sin `setfacl`, `chmod -R a+rX kronllm`, que deja leer las claves a cualquiera de tu equipo. En Windows y macOS no hace falta.

### Copia

**La copia no lleva la clave maestra.** Guárdala aparte, una vez y después de cada `rotate-master-key`: sin ella la copia no se recupera. [Por qué](arquitectura.md#copia-y-restauración).

```bash
mkdir copias claves
docker compose exec -T kronllm kronllm backup /data/copia.sqlite3   # con KronLLM en marcha
docker compose cp kronllm:/data/copia.sqlite3 copias/copia.sqlite3
docker compose cp kronllm:/data/master.key claves/master.key       # lleva esta a otro sitio
```

**Para restaurar,** en un volumen sin datos y antes de arrancar. En Linux, antes: `setfacl -R -m u:10001:rX copias claves`.

```bash
docker compose down --volumes   # borra el volumen actual, con todo lo que tenga
docker compose run --rm --no-deps --volume ./copias:/copias:ro --volume ./claves:/claves:ro kronllm restore /copias/copia.sqlite3 --key /claves/master.key
docker compose up -d --wait
```

Git ignora `copias` y `claves`.

### Errores de las órdenes

Una orden que falla termina con 1 y escribe en la salida de errores `kronllm: [código] mensaje`. **Decide por el código;** el mensaje dice qué corregir. Si termina con 2, la orden está mal escrita: `--help` dice cómo es.

| Código | Qué falla | Qué hacer |
|---|---|---|
| `configuration` | Una variable `KRONLLM_` falta o está mal | Corregir la que nombra el mensaje |
| `master_key` | La clave maestra falta o no se puede leer | No crear otra: recuperarla de la [copia](#copia). `doctor` lo detalla |
| `database` | La base no responde o no está al día | Ejecutar `doctor` |
| `catalog` | `kronllm.toml`, un proveedor, un alias o una credencial | Corregir lo que dice el mensaje y repetir `apply` |
| `access` | El propietario, su contraseña o una clave de API | Lo que dice el mensaje |
| `installation` | Instalar, copiar o restaurar | Lo que dice el mensaje |
| `usage` | Lo que se pide a `kronllm usage` | Lo que dice el mensaje |
| `budget` | Un presupuesto mal escrito o que no existe | Lo que dice el mensaje; `budgets list` dice cuáles hay |
| `tenancy` | Una organización o un proyecto que no existe o ya existe | Lo que dice el mensaje; `orgs list` y `projects list` dicen cuáles hay |
| `invalid` | Un valor que no cumple las reglas, como una contraseña corta | Cambiarlo |
| `order` | Algo que da quien escribe la orden, como `--password-file` cuando no hay terminal | Lo que dice el mensaje |
| `not_ready` | `kronllm health`: el servidor no responde o no está listo | Ejecutar `doctor` |

`doctor --json` lleva sus [propios códigos](arquitectura.md#diagnóstico), uno por comprobación. Una prueba comprueba que estas tablas tienen todos los códigos del código ([prueba](../tests/test_docs.py)).

### Sin Docker

Con [uv](https://docs.astral.sh/uv/) y una carpeta vacía para los datos, fuera del proyecto. Las rutas de `kronllm.toml` van con `/`, también en Windows, y lo que esté en tu equipo se llama por `localhost`. En PowerShell, `$env:KRONLLM_DATA_DIR = "C:/kronllm"`:

```bash
export KRONLLM_DATA_DIR=/ruta/absoluta/a/la/carpeta
export KRONLLM_PRIVATE_PROVIDERS=localhost:11434
uv run kronllm migrate                          # prepara la base de datos y la clave maestra
uv run kronllm apply --file ruta/kronllm.toml   # sin --file, el de la carpeta actual
uv run kronllm keys create app > ruta/clave
uv run kronllm doctor --json
uv run kronllm serve                            # atiende en http://127.0.0.1:8070/v1
```

La copia, con `uv run kronllm backup ruta/copia.sqlite3`; `master.key` está en la carpeta de datos.

### Validación en escritorio (pendiente)

Para comprobar Docker Compose en un **Windows o macOS real** con Docker Desktop y contenedores Linux, usa el repositorio clonado, uv y Ollama en el equipo. Debe estar ejecutándose con la nube desactivada ([modo local de Ollama](https://docs.ollama.com/faq), `OLLAMA_NO_CLOUD=1` antes de iniciarlo) y un modelo ya descargado; elige el nombre exacto de `ollama list`. El puerto 8070 debe estar libre. Esta prueba crea y borra solo su propio proyecto y volumen de Compose, sin usar tu instalación ni una credencial externa.

En PowerShell:

```powershell
uv run python deploy/build_image.py
$env:KRONLLM_TEST_IMAGE = "kronllm:$(uv version --short)"
$env:KRONLLM_TEST_OLLAMA_MODEL = "llama3.2:latest" # sustituye por tu modelo local ya instalado
uv run pytest tests/test_compose.py -k desktop -s
```

En macOS:

```bash
uv run python deploy/build_image.py
export KRONLLM_TEST_IMAGE="kronllm:$(uv version --short)"
export KRONLLM_TEST_OLLAMA_MODEL="llama3.2:latest" # sustituye por tu modelo local ya instalado
uv run pytest tests/test_compose.py -k desktop -s
```

Conserva la línea de resultados (SO, arquitectura, imagen, arranque desde volumen vacío y tiempo de respuesta real). No se cuentan las pruebas simuladas ni las omitidas como resultado de escritorio. La prueba no descarga el modelo, no imprime claves ni respuestas, y no publica una imagen. `T1-11` sigue abierta hasta obtener la evidencia de los dos sistemas.

## 2. Preparar el proyecto

El objetivo: **una sola dirección, una clave y un nombre de modelo, leídos del entorno.** Sirve hoy y no ata el proyecto a KronLLM.

**Busca** dónde se llama a un modelo:

```bash
git grep -nIiE "openai|anthropic|groq|gemini|ollama|chat/completions|/v1/embeddings"
```

**Elige** según lo que encuentres:

| El proyecto… | Haz |
|---|---|
| No usa ningún modelo | Añade el SDK de OpenAI de su lenguaje y un único módulo que lo llame |
| Usa un SDK de OpenAI o un framework compatible | Cambia solo la configuración: [tabla](#dónde-se-cambia-la-dirección) |
| Llama por HTTP a `…/chat/completions` | Saca la dirección a una variable |
| Usa el SDK propio de Anthropic o Gemini | Pásalo a Chat Completions solo si el usuario lo acepta: se pierden funciones propias de ese proveedor |
| Ya tiene varios proveedores y una opción «compatible con OpenAI» | No toques código: usa esa opción |

**Define** las tres variables. Si el proyecto ya tiene las suyas, respeta sus nombres:

| Variable | Directo a Ollama | Con KronLLM |
|---|---|---|
| `LLM_BASE_URL` | `http://localhost:11434/v1` | `http://localhost:8070/v1`, o `http://kronllm:8070/v1` desde otro contenedor |
| `LLM_API_KEY` | Cualquier texto: Ollama no la mira | `kllm_…` |
| `LLM_MODEL` | Un modelo descargado | Un alias, como `asistente` |

```python
import os
from openai import OpenAI

client = OpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"])
answer = client.chat.completions.create(
    model=os.environ["LLM_MODEL"],
    messages=[{"role": "user", "content": "Hola"}],
)
```

En JavaScript o TypeScript, con el paquete `openai`:

```javascript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: process.env.LLM_BASE_URL, apiKey: process.env.LLM_API_KEY });
const answer = await client.chat.completions.create({
  model: process.env.LLM_MODEL,
  messages: [{ role: "user", content: "Hola" }],
});
```

Con LangChain, con el paquete `langchain-openai`:

```py
import os
from langchain_openai import ChatOpenAI

model = ChatOpenAI(
    base_url=os.environ["LLM_BASE_URL"],
    api_key=os.environ["LLM_API_KEY"],
    model=os.environ["LLM_MODEL"],
)
answer = model.invoke("Hola")
```

En Java, con `com.openai:openai-java`:

```java
import com.openai.client.OpenAIClient;
import com.openai.client.okhttp.OpenAIOkHttpClient;
import com.openai.models.chat.completions.ChatCompletion;
import com.openai.models.chat.completions.ChatCompletionCreateParams;

public class Ejemplo {
    public static void main(String[] args) {
        OpenAIClient client = OpenAIOkHttpClient.builder()
            .baseUrl(System.getenv("LLM_BASE_URL"))
            .apiKey(System.getenv("LLM_API_KEY"))
            .build();
        ChatCompletion answer = client.chat().completions().create(
            ChatCompletionCreateParams.builder()
                .model(System.getenv("LLM_MODEL"))
                .addUserMessage("Hola")
                .build());
        System.out.println(answer.choicesOrThrow().get(0).messageOrThrow().content().orElse(""));
    }
}
```

En Go, con `github.com/openai/openai-go/v3`:

```go
package main

import (
	"context"
	"fmt"
	"os"

	"github.com/openai/openai-go/v3"
	"github.com/openai/openai-go/v3/option"
)

func main() {
	client := openai.NewClient(
		option.WithBaseURL(os.Getenv("LLM_BASE_URL")),
		option.WithAPIKey(os.Getenv("LLM_API_KEY")),
	)
	answer, err := client.Chat.Completions.New(context.Background(), openai.ChatCompletionNewParams{
		Model:    os.Getenv("LLM_MODEL"),
		Messages: []openai.ChatCompletionMessageParamUnion{openai.UserMessage("Hola")},
	})
	if err != nil {
		panic(err)
	}
	fmt.Println(answer.Choices[0].Message.Content)
}
```

Todos estos ejemplos se ejecutan en la CI contra KronLLM, con el SDK oficial de cada lenguaje ([prueba](../tests/test_contract.py)).

### Dónde se cambia la dirección

Comprobado en el repositorio de cada uno el 2026-12-26. Contra KronLLM solo se prueban los de Python y JavaScript, con los ejemplos de arriba.

| SDK | En el código | Por entorno |
|---|---|---|
| [Python](https://github.com/openai/openai-python) | `OpenAI(base_url=…)` | `OPENAI_BASE_URL` |
| [JavaScript y TypeScript](https://github.com/openai/openai-node) | `new OpenAI({ baseURL })` | `OPENAI_BASE_URL` |
| [Java](https://github.com/openai/openai-java) | `baseUrl` | `OPENAI_BASE_URL` |
| [.NET](https://github.com/openai/openai-dotnet) | `Endpoint` en las opciones del cliente | — |
| [Go](https://github.com/openai/openai-go) | `option.WithBaseURL(…)` | `OPENAI_BASE_URL` |
| [LangChain](https://github.com/langchain-ai/langchain) | `ChatOpenAI(base_url=…)` | `OPENAI_API_BASE` |

**Go exige HTTPS** salvo en `localhost`, y ahí pide `option.WithUnsafeAllowHTTP()`. Entre contenedores, `http://kronllm:8070` no le vale: hace falta un proxy con TLS.

## 3. Ceñirse al contrato

Lo que se salga de aquí se rechaza con un error; no se ignora en silencio. Una [prueba](../tests/test_docs.py) comprueba que esta lista es la del código.

**Campos admitidos:** `model`, `messages`, `tools`, `tool_choice`, `parallel_tool_calls`, `stop`, `seed`, `max_completion_tokens`, `max_tokens`, `temperature`, `top_p`, `reasoning_effort`, `response_format`, `stream`, `stream_options`.

- **No se admiten** `n`, `user`, `store` ni `metadata`. Si el proyecto los envía, anótalo.
- **`model` es un alias.** No escribas en el código el nombre real de un modelo.
- **Las herramientas las ejecuta la aplicación.** KronLLM solo transporta la llamada.
- **El campo `kronllm`** de un mensaje del asistente se devuelve intacto en el turno siguiente. Si se pierde, la conversación sigue, sin el razonamiento anterior.

### Respuestas en JSON

`response_format` admite `{"type": "json_object"}`, que da un objeto cualquiera, y `{"type": "json_schema", "json_schema": {"name": …, "schema": …}}`, que sigue tu esquema. Con `"strict": true`, OpenAI y Groq lo garantizan o rechazan la petición. KronLLM lo transporta, pero **no comprueba la respuesta**.

- **Di en los mensajes que quieres JSON.** OpenAI rechaza `json_object` si no aparece esa palabra, y Groq pide lo mismo.
- **Valida lo que llega.** Si `finish_reason` es `length`, el JSON está cortado; si hay `refusal`, no hay JSON.
- **Si el modelo no puede,** 400 `unsupported_capability`. Prueba `json_object`, simplifica el esquema o pide un alias de otro modelo.
- **Con Groq,** `json_schema` no va con streaming ni con herramientas. Sin `strict`, puede dar 400 `provider_rejected` si el modelo se aparta del esquema.
- **Con Ollama,** los modelos que ejecuta en su nube no lo admiten, y KronLLM no los distingue: puede que no avise.

Comprobado en la documentación de [OpenAI](https://developers.openai.com/api/docs/guides/structured-outputs), [Groq](https://console.groq.com/docs/structured-outputs) y [Ollama](https://github.com/ollama/ollama/blob/main/docs/capabilities/structured-outputs.mdx) el 2026-12-28. Sin probar con cuentas reales.

### Rutas y errores

Es lo que responde el servidor del repositorio ([pruebas](../tests/test_server.py)); la imagen publicada aún no lo trae.

`GET /v1/models`, `POST /v1/chat/completions` y `POST /v1/embeddings`, con `Authorization: Bearer kllm_…`. Cada modelo de `/v1/models` trae `capabilities`: lo que se sabe que admite, cada dato con su `value` y su `source`: `declared`, si lo dice `kronllm.toml`, o `catalog`, con la página del proveedor (`url`) y el día en que se leyó (`checked`). Lo desconocido no aparece. En embeddings se admiten `model`, `input` (un texto o hasta 2048), `dimensions` y `encoding_format`. El cuerpo es `application/json`, de 20 MiB como mucho.

Un error tiene la forma de OpenAI. **Decide por `code`,** no por el mensaje:

| `code` | HTTP | Qué hacer |
|---|---|---|
| `invalid_api_key` | 401 | Revisar `LLM_API_KEY` |
| `invalid_metrics_token` | 401 | Solo en `/metrics`: revisar el token de Prometheus, no la clave de la aplicación |
| `model_not_found` | 404 | Usar un alias de `/v1/models`: ese no existe o la clave no puede usarlo |
| `unsupported_parameter`, `invalid_request` | 400 | Corregir el campo que dice `param` |
| `unsupported_capability` | 400 | El modelo de ese alias no puede cumplir lo pedido; el mensaje dice qué |
| `output_limit_exceeded` | 400 | Tu organización o tu proyecto ponen un tope a la salida: pedir menos `max_tokens` |
| `context_length_exceeded` | 400 | No cabe en el modelo de ese alias: acortar los mensajes o pedir menos `max_tokens`, según `param` |
| `request_too_large`, `unsupported_media_type`, `request_timeout` | 413, 415, 408 | Corregir el envío |
| `not_found`, `method_not_allowed` | 404, 405 | Corregir la ruta o el método: solo existen las tres de arriba |
| `provider_rejected` | 400 | El proveedor no acepta la petición; el motivo, si lo da, va entre paréntesis |
| `provider_rate_limited`, `provider_overloaded`, `provider_unreachable` | 429, 503, 503 | Esperar y repetir. Los SDK de OpenAI lo hacen solos |
| `rate_limited` | 429 | Tu clave, o los destinos de ese alias, van al límite de peticiones por minuto o a la vez que fijó quien administra. `retry-after` dice cuánto esperar; los SDK de OpenAI lo respetan solos |
| `idempotency_key_reused`, `idempotency_in_progress` | 422, 409 | Esa `Idempotency-Key` ya se usó con otro cuerpo, o la primera petición con ella sigue en curso pasado el tiempo límite |
| `budget_exceeded` | 429 | Se acabó el presupuesto del mes de tu clave, su proyecto o su organización. No se arregla esperando un poco: lo cambia quien administra |
| `budget_unpriced` | 503 | Hay presupuesto y ningún destino de ese alias tiene precio: lo arregla quien administra |
| `provider_paused` | 503 | Los destinos de ese alias fallan una y otra vez, y KronLLM espera antes de volver a probar. `retry-after` dice cuánto |
| `provider_interrupted`, `provider_failed` | 502 | **Pudo cobrarse.** No lo repitas sin que lo decida una persona |
| `provider_quota`, `provider_credential`, `provider_model_not_found`, `provider_blocked`, `credential_unreadable` | 502; el último, 503 | Lo arregla quien administra KronLLM |
| `unavailable`, `internal_error` | 503, 500 | Fallo de KronLLM |

- **Un stream puede fallar después de un 200.** Entonces llega un `error` dentro y no llega `[DONE]`. El SDK de OpenAI para Python lo lanza como excepción.
- **`Idempotency-Key`** evita cobrar dos veces lo mismo: si la aplicación repite una petición con la misma cabecera y el mismo cuerpo, también a la vez, solo una llega al proveedor y las demás reciben su respuesta, con `idempotent-replayed: true`. Usa un texto visible de hasta 255 caracteres, como un UUID, distinto por petición. Dura 24 horas, por clave y ruta. Un 429 o un 503 no se guarda: se puede repetir.
- **`x-should-retry: false`** acompaña a lo que no conviene repetir, también a lo que KronLLM ya repitió. El SDK de Python lo respeta; si llamas por HTTP, respétalo tú.
- **`x-kronllm-dropped-params`** dice qué se omitió porque ese modelo no lo admite.
- **`x-request-id`** va en toda respuesta. Anótalo al registrar un error: con él, quien administra KronLLM encuentra la petición en la salida de `serve`. En el SDK de Python es `error.request_id`.
- **`x-correlation-id`,** si la aplicación envía un UUID o una traza hexadecimal, se devuelve y se anota al lado.

Sin clave, `GET /health/live` dice si KronLLM responde y `GET /health/ready`, si está listo o qué le falla. Ninguna mira a los proveedores: para eso está `doctor`.

`kronllm usage` suma los tokens de cada alias, y `kronllm usage --each` enseña cada petición con su `x-request-id`.

## 4. Reglas

1. **La clave vive en el servidor.** Nunca en el navegador, en una app móvil, en el repositorio ni en tu respuesta al usuario.
2. Pon las variables en `.env.example` **sin valores**, y comprueba que `.env` está en `.gitignore`.
3. **No mandes fuera lo que el proyecto retiene.** Si exige consentimiento antes de usar un proveedor externo, esa condición se queda en la aplicación.
4. **Deja vuelta atrás:** el camino anterior debe volver cambiando variables, sin tocar código.
5. No borres las pruebas ni el modo sin modelo que ya tenga el proyecto.

## 5. Dar por terminado

- [ ] Una llamada real devuelve texto. Si usa streaming, los trozos llegan de uno en uno.
- [ ] Con una clave incorrecta, la aplicación da un error claro y no se cuelga.
- [ ] Las pruebas del proyecto pasan.
- [ ] `git diff` no contiene ninguna clave.
- [ ] El usuario sabe qué variables rellenar, qué se probó de verdad y contra qué proveedor.

## Proyectos Kron

Leído en su código el 2026-12-26. **Ninguno está conectado todavía**; cambiarlos necesita permiso en su repositorio.

| Proyecto | Dónde | Qué cambia | Bloqueo |
|---|---|---|---|
| **KronLearn** | `backend/shared/kronlearn_shared/ai/` y `deploy/docker-compose.yml` | Solo entorno: `LLM_PROVIDER=openai_compatible`, `LLM_BASE_URL`, `LLM_API_KEY` y `LLM_MODEL` | Ninguno conocido. Su modo JSON envía `json_object`, que ya se admite ([prueba](../tests/test_server.py)) |
| **KronDocs** | `RagDocsChat` y `AgentOrchestrator`, en `backend/` | Los dos ya saben usar `openai_compatible`, con `allow_local` para una dirección privada. Falta poder elegirlo | Código: `backend/WorkspaceControl/app/interfaces/api/routes/integrations_routes.py` solo acepta `groq` y `ollama` como proveedor activo |
| **KronFlow** | `backend/agent/app/infrastructure/llm/groq.py` | Código: la dirección de Groq está fija, y su prueba la comprueba | Costo: su tabla de precios no conoce los alias y daría «desconocido» |

- **KronLearn** descarta `openai_compatible` si el estudiante no aceptó el uso de IA externa. **No declares KronLLM como `ollama` para evitarlo:** un alias puede acabar en un proveedor externo.
- **KronFlow** aplica la misma regla con `allow_external_ai_transfer`. No la quites.
- **KronDocs** calcula sus embeddings en local, con 384 dimensiones. Se quedan como están: cambiarlos obliga a reindexar.
- `StudioLlmClient`, en `KnowledgeStudio` de KronDocs, solo se usa en sus pruebas.
