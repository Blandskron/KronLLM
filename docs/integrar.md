# Integrar KronLLM en un proyecto

Manual para el agente, o la persona, que conecta **otro** proyecto a KronLLM. Para cambiar KronLLM, lee [AGENTS.md](../AGENTS.md).

> **Hoy solo se puede hacer la mitad.** El servidor existe en el repositorio, pero todavía no hay una orden para registrar un proveedor, y la imagen publicada, `0.0.0`, que también es `latest`, solo responde a `--version` y `--help`. Puedes dejar el proyecto [preparado](#1-preparar-el-proyecto) y funcionando contra un proveedor compatible. Conectarlo a KronLLM será cambiar tres valores cuando salga la [0.1](../ROADMAP.md#e1-un-agente-lo-integra). No le digas al usuario que KronLLM está en marcha.

## 0. Comprobar qué hay

```bash
docker run --rm blandskron/kronllm:latest --version
```

| Responde | Qué hacer |
|---|---|
| `kronllm 0.0.0` | Haz el paso 1 contra Ollama o el proveedor que ya use el proyecto, y dile al usuario qué falta |
| `0.1.0` o posterior | Este manual se ha quedado antiguo: usa el de esa versión |

## 1. Preparar el proyecto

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

| Variable | Hoy, con Ollama | Con KronLLM |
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

### Dónde se cambia la dirección

Comprobado en el repositorio de cada uno el 2026-12-26. Sin probar todavía contra KronLLM.

| SDK | En el código | Por entorno |
|---|---|---|
| [Python](https://github.com/openai/openai-python) | `OpenAI(base_url=…)` | `OPENAI_BASE_URL` |
| [JavaScript y TypeScript](https://github.com/openai/openai-node) | `new OpenAI({ baseURL })` | `OPENAI_BASE_URL` |
| [Java](https://github.com/openai/openai-java) | `baseUrl` | `OPENAI_BASE_URL` |
| [.NET](https://github.com/openai/openai-dotnet) | `Endpoint` en las opciones del cliente | — |
| [Go](https://github.com/openai/openai-go) | `option.WithBaseURL(…)` | `OPENAI_BASE_URL` |
| [LangChain](https://github.com/langchain-ai/langchain) | `ChatOpenAI(base_url=…)` | `OPENAI_API_BASE` |

**Go exige HTTPS** salvo en `localhost`, y ahí pide `option.WithUnsafeAllowHTTP()`. Entre contenedores, `http://kronllm:8070` no le vale: hace falta un proxy con TLS.

## 2. Ceñirse al contrato

Lo que se salga de aquí se rechaza con un error; no se ignora en silencio. Una [prueba](../tests/test_docs.py) comprueba que esta lista es la del código.

**Campos admitidos:** `model`, `messages`, `tools`, `tool_choice`, `parallel_tool_calls`, `stop`, `seed`, `max_completion_tokens`, `max_tokens`, `temperature`, `top_p`, `reasoning_effort`, `stream`, `stream_options`.

- **Todavía no:** `response_format` ([T1-13](../ROADMAP.md#e1-un-agente-lo-integra)). Tampoco `n`, `user`, `store` ni `metadata`. Si el proyecto los envía, anótalo.
- **`model` es un alias.** No escribas en el código el nombre real de un modelo.
- **Las herramientas las ejecuta la aplicación.** KronLLM solo transporta la llamada.
- **El campo `kronllm`** de un mensaje del asistente se devuelve intacto en el turno siguiente. Si se pierde, la conversación sigue, sin el razonamiento anterior.

### Rutas y errores

Es lo que responde el servidor del repositorio ([pruebas](../tests/test_server.py)); la imagen publicada aún no lo trae.

`GET /v1/models`, `POST /v1/chat/completions` y `POST /v1/embeddings`, con `Authorization: Bearer kllm_…`. En embeddings se admiten `model`, `input` (un texto o hasta 2048), `dimensions` y `encoding_format`. El cuerpo es `application/json`, de 20 MiB como mucho.

Un error tiene la forma de OpenAI. **Decide por `code`,** no por el mensaje:

| `code` | HTTP | Qué hacer |
|---|---|---|
| `invalid_api_key` | 401 | Revisar `LLM_API_KEY` |
| `model_not_found` | 404 | Usar un alias de `/v1/models`: ese no existe o la clave no puede usarlo |
| `unsupported_parameter`, `invalid_request` | 400 | Corregir el campo que dice `param` |
| `unsupported_capability` | 400 | El modelo de ese alias no puede cumplir lo pedido |
| `request_too_large`, `unsupported_media_type`, `request_timeout` | 413, 415, 408 | Corregir el envío |
| `provider_rejected` | 400 | El proveedor no acepta la petición; el motivo, si lo da, va entre paréntesis |
| `provider_rate_limited`, `provider_overloaded`, `provider_unreachable` | 429, 503, 503 | Esperar y repetir. Los SDK de OpenAI lo hacen solos |
| `provider_interrupted`, `provider_failed` | 502 | **Pudo cobrarse.** No lo repitas sin que lo decida una persona |
| `provider_quota`, `provider_credential`, `provider_model_not_found`, `provider_blocked`, `credential_unreadable` | 502; el último, 503 | Lo arregla quien administra KronLLM |
| `unavailable`, `internal_error` | 503, 500 | Fallo de KronLLM |

- **Un stream puede fallar después de un 200.** Entonces llega un `error` dentro y no llega `[DONE]`. El SDK de OpenAI para Python lo lanza como excepción.
- **`x-should-retry: false`** acompaña a lo que no conviene repetir. El SDK de Python lo respeta; si llamas por HTTP, respétalo tú.
- **`x-kronllm-dropped-params`** dice qué se omitió porque ese modelo no lo admite.

## 3. Reglas

1. **La clave vive en el servidor.** Nunca en el navegador, en una app móvil, en el repositorio ni en tu respuesta al usuario.
2. Pon las variables en `.env.example` **sin valores**, y comprueba que `.env` está en `.gitignore`.
3. **No mandes fuera lo que el proyecto retiene.** Si exige consentimiento antes de usar un proveedor externo, esa condición se queda en la aplicación.
4. **Deja vuelta atrás:** el camino anterior debe volver cambiando variables, sin tocar código.
5. No borres las pruebas ni el modo sin modelo que ya tenga el proyecto.

## 4. Dar por terminado

- [ ] Una llamada real devuelve texto. Si usa streaming, los trozos llegan de uno en uno.
- [ ] Con una clave incorrecta, la aplicación da un error claro y no se cuelga.
- [ ] Las pruebas del proyecto pasan.
- [ ] `git diff` no contiene ninguna clave.
- [ ] El usuario sabe qué variables rellenar, qué se probó de verdad y contra qué proveedor.

## Proyectos Kron

Leído en su código el 2026-12-26. **Ninguno está conectado todavía**; cambiarlos necesita permiso en su repositorio.

| Proyecto | Dónde | Qué cambia | Bloqueo |
|---|---|---|---|
| **KronLearn** | `backend/kronlearn-shared/kronlearn_shared/ai/` y `deploy/docker-compose.yml` | Solo entorno: `LLM_PROVIDER=openai_compatible`, `LLM_BASE_URL`, `LLM_API_KEY` y `LLM_MODEL` | Su modo JSON envía `response_format`: hoy se rechazaría y saltaría al siguiente proveedor de su cadena |
| **KronDocs** | `RagDocsChat` y `AgentOrchestrator`, en `backend/` | Los dos ya saben usar `openai_compatible`, con `allow_local` para una dirección privada. Falta poder elegirlo | Código: `backend/WorkspaceControl/app/interfaces/api/routes/integrations_routes.py` solo acepta `groq` y `ollama` como proveedor activo |
| **KronFlow** | `backend/agent/app/infrastructure/llm/groq.py` | Código: la dirección de Groq está fija, y su prueba la comprueba | Costo: su tabla de precios no conoce los alias y daría «desconocido» |

- **KronLearn** descarta `openai_compatible` si el estudiante no aceptó el uso de IA externa. **No declares KronLLM como `ollama` para evitarlo:** un alias puede acabar en un proveedor externo.
- **KronFlow** aplica la misma regla con `allow_external_ai_transfer`. No la quites.
- **KronDocs** calcula sus embeddings en local, con 384 dimensiones. Se quedan como están: cambiarlos obliga a reindexar.
- `StudioLlmClient`, en `KnowledgeStudio` de KronDocs, solo se usa en sus pruebas.
