# Investigación: qué existe y qué aprovecha KronLLM

Consultado el 2026-12-23. **Leído** significa que se abrió la fuente original; **buscador**, que solo se leyó su resumen en una búsqueda y hay que confirmarlo antes de depender de ello.

## Conclusión

1. **El hueco es de operación, no de funciones.** Los gateways autohospedados maduros piden varios servicios o reservan parte del gobierno para una licencia comercial. KronLLM apunta a un contenedor, sin licencia de pago y con permisos, auditoría y presupuestos incluidos.
2. **La seguridad es la diferencia principal.** Un gateway guarda las credenciales de todos los proveedores. En 2026, el más usado sufrió un paquete malicioso, una inyección SQL previa a la autenticación y decenas de avisos. Casi todos responden a pocos patrones, que aquí se excluyen por contrato ([seguridad](seguridad.md#lecciones-de-avisos-ajenos)).
3. **«Compatible con OpenAI» no basta como formato interno.** Los proveedores descartan campos en silencio y tienen conceptos que ese formato no expresa ([ADR-06](decisiones.md#adr-06)).
4. **El propio ecosistema ya repite este trabajo.** KronCode, KronDocs y KronFlow tienen cada uno su cliente de modelos.

## Comparación

| Plataforma | Lo mejor | Límite para este objetivo | Qué toma KronLLM | Fuente |
|---|---|---|---|---|
| **LiteLLM** | Más de 140 proveedores, claves virtuales, presupuestos y fallbacks | SSO, SCIM, registro de auditoría y administradores de organización y equipo son de pago. Recomienda 1 vCPU y 4 GiB por proceso, y Redis con más de una instancia. 27 dependencias directas. Historial de seguridad de 2026 | Claves virtuales, presupuestos jerárquicos. Un solo dueño de las tareas periódicas | Leído: [producción](https://docs.litellm.ai/docs/proxy/prod), [Enterprise](https://docs.litellm.ai/docs/enterprise), [licencia](https://github.com/BerriAI/litellm/blob/main/LICENSE) |
| **OpenRouter** | Enrutado por precio, latencia y rendimiento; `allow_fallbacks`, `require_parameters`, `data_collection`, `max_price` | Servicio alojado. Por defecto un proveedor puede recibir parámetros que ignora | Preferencias por petición, tope de precio y filtro por política de datos, pero con el valor seguro por defecto | Leído: [selección de proveedor](https://openrouter.ai/docs/guides/routing/provider-selection) |
| **Portkey** | Gateway ligero y configuración declarativa de reintentos, fallback y guardrails; MIT | Palo Alto Networks completó su compra el 2026-05-29. Última versión publicada en GitHub: v1.15.2, de enero de 2026 | Política de enrutado como dato versionado, no como código | Leído: [GitHub](https://github.com/Portkey-AI/gateway). Buscador: [compra](https://www.paloaltonetworks.com/company/press/2026/palo-alto-networks-completes-acquisition-of-portkey-to-secure-ai-agents) |
| **Microsoft Foundry** (antes Azure AI Foundry) | Model router, un modelo que elige modelo; límites de tokens e identidad gestionada con API Management | Ligado a Azure | Presupuesto de tokens como política. El enrutado aprendido queda como experimento | Buscador: [model router](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/model-router), [gateway](https://learn.microsoft.com/azure/api-management/genai-gateway-capabilities) |
| **Amazon Bedrock** | API Converse uniforme, guardrails, inferencia entre regiones | Ligado a AWS. `bedrock-runtime` ya ofrece también Chat Completions, Responses y Messages, y admite clave de API además de SigV4 | Bloques de contenido tipados en el modelo canónico. Integrarlo cuesta menos de lo previsto | Leído: [endpoints](https://docs.aws.amazon.com/bedrock/latest/userguide/endpoints.html) |
| **Google Vertex AI** | Gemini y Model Garden tras una API; compatibilidad con OpenAI | Ligado a Google Cloud. Los parámetros no admitidos se ignoran | Confirma la necesidad de avisar de lo descartado | Buscador: [compatibilidad](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/migrate/openai/overview) |
| **Kong AI Gateway** | Plugins, balanceo por varios algoritmos, caché semántica | AI Proxy Advanced, con el balanceo, es solo Enterprise. Exige operar Kong | Algoritmos de balanceo como estrategia intercambiable | Leído: [AI Proxy Advanced](https://developer.konghq.com/plugins/ai-proxy-advanced/) |
| **Ollama** | Modelos locales con una orden; subconjunto de la API de OpenAI, con Responses sin estado | No es un gateway: sin organizaciones ni presupuestos | Primer proveedor del recorrido: permite probar KronLLM sin cuenta ni gasto | Leído: [compatibilidad](https://docs.ollama.com/api/openai-compatibility) |
| **Langfuse** | Trazas, prompts versionados con etiquetas, datasets y evaluaciones | Web, worker, PostgreSQL, ClickHouse, Redis y S3. Roles por proyecto, retención, enmascarado y auditoría exigen licencia | Etiquetas que apuntan a una versión de prompt. Se integra por OpenTelemetry en vez de competir con él | Leído: [licencias](https://langfuse.com/self-hosting/license-key). Buscador: [arquitectura](https://langfuse.com/self-hosting) |

## Hechos que condicionan el diseño

| Hecho | Consecuencia | Fuente |
|---|---|---|
| Anthropic declara que su capa compatible con OpenAI es para probar y comparar, no para producción. Ignora `reasoning_effort`, `seed` y `strict`, y no admite caché de prompts | Adaptador nativo de Messages | Leído: [compatibilidad](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk) |
| Sus modelos desde Claude 4.7 responden 400 a un `temperature` menor que 1 | Capacidades y parámetros se registran por **modelo**, no por proveedor | La misma |
| Con herramientas, los bloques de razonamiento deben devolverse exactamente como llegaron | El modelo canónico conserva datos opacos del proveedor | Leído: [errores](https://platform.claude.com/docs/en/api/errors) |
| Su versión de API `2026-10-21` retira `temperature`, `top_p` y `top_k`: enviarlos es un 400 en todos los modelos | El adaptador nace con esa versión y declara la pérdida | Leído: [versiones](https://platform.claude.com/docs/en/api/versioning) |
| En sus modelos recientes, el razonamiento firmado está ligado a la **cuenta**, y a las instrucciones, herramientas y mensajes anteriores. En otra cuenta se descarta sin error; si cambia lo anterior, puede ser un 400 | Repartir una conversación entre dos credenciales la empeora sin avisar: el enrutado preferirá la misma. Nada del gateway reescribe el historial | Leído: [razonamiento conservado](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking) |
| Mientras razonan en silencio, llegan eventos sin texto; un gateway que los descarta provoca tiempos agotados. La propia página lo cuenta de LiteLLM | El canónico tiene un evento de actividad, que se reenvía como comentario SSE | Leído: [bloques](https://platform.claude.com/docs/en/build-with-claude/thinking/reference/blocks) |
| Gemini 3 y 4 responden 400 si falta la firma de una llamada del turno en curso. Google llama *legacy* a `generateContent` y recomienda Interactions | Firmas en su bloque exacto; protocolo por confirmar en T2-06 | Leído: [firmas](https://ai.google.dev/gemini-api/docs/thought-signatures?generate-content=true), [índice](https://aistudio.google.com/llms.txt) |
| DeepSeek devuelve el razonamiento en `reasoning_content` y pide reenviarlo con herramientas; vLLM renombró ese campo a `reasoning` | El nombre del campo es un dato del perfil | Leído: [DeepSeek](https://api-docs.deepseek.com/guides/thinking_mode), [vLLM](https://github.com/vllm-project/vllm/blob/main/docs/features/reasoning_outputs.md) |
| Un 429 puede ser un límite momentáneo o un tope de gasto que no se resuelve reintentando. `x-should-retry` y `retry-after` dicen qué hacer. Un stream puede fallar después de un 200 | Clasificar errores; no reintentar por código HTTP | La misma |
| Responses gana terreno con la especificación abierta Open Responses, pero muchos proveedores solo la ofrecen sin estado | Chat Completions primero; Responses sin estado en la 1.1 | Leído: [Ollama](https://docs.ollama.com/api/openai-compatibility). Buscador: [Open Responses](https://openresponses.org/specification) |
| Las convenciones GenAI de OpenTelemetry siguen en *Development* y se mudaron a su propio repositorio | Los nombres `gen_ai.*` viven en un solo módulo, con versión fijada | Buscador: [convenciones](https://github.com/open-telemetry/semantic-conventions-genai) |
| En Django, un solo middleware síncrono obliga a usar un hilo por petición | El plano de datos no comparte la pila de middleware de la consola | Leído: [Django asíncrono](https://docs.djangoproject.com/en/5.2/topics/async/) |
| Existe una edición 2026 del OWASP GenAI LLM Top 10 | Es la referencia del modelo de amenazas | Leído: [lista](https://github.com/GenAI-Security-Project/GenAI-LLM-Top10) |

Leídos el 2026-12-23, para la [auditoría](../ROADMAP.md#prioridades-de-la-auditoría):

| Hecho | Consecuencia | Fuente |
|---|---|---|
| Leer de caché cuesta hasta un 95 % menos en OpenAI, un 95 % en Gemini 4 y un 90 % en casi todo Anthropic. Hay un mínimo: 1.024 tokens visibles desde GPT-5.6, 4.096 en Gemini 4 | El descuento es por token leído, no sobre la factura | [OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching), [Gemini](https://ai.google.dev/gemini-api/docs/caching), [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Escribir en caché cuesta 1,25 veces la entrada en GPT-5.6 y en Anthropic, donde una hora cuesta 2. Gemini 4 lo cobrará a 1,25 desde el 2027-01-12 | El precio distingue la escritura y su duración | Las mismas |
| En OpenAI y Gemini la caché es automática. En Anthropic hay que pedirla con `cache_control` | El adaptador de Anthropic aún no la pide: hoy no habría ahorro | Las mismas |
| Los lotes cuestan la mitad en los tres, y tardan hasta 24 horas en OpenAI | T10-03 | [OpenAI](https://developers.openai.com/api/docs/guides/batch), [Anthropic](https://platform.claude.com/docs/en/build-with-claude/batch-processing), [Gemini](https://ai.google.dev/gemini-api/docs/batch-api) |
| *Flex* cobra como los lotes, pero responde en la misma petición. Sin cupo, OpenAI da un 429 `flex_unavailable` que no se cobra, y Gemini, un 503. En Gemini está en *preview* | T10-06. El código del error importa tanto como su número | [OpenAI](https://developers.openai.com/api/docs/guides/flex-processing), [Gemini](https://ai.google.dev/gemini-api/docs/flex-inference) |

## El caso LiteLLM

| Qué ocurrió en 2026 | Qué enseña | Fuente |
|---|---|---|
| El 24 de marzo se publicaron en PyPI las versiones maliciosas 1.82.7 y 1.82.8, que robaban credenciales. El token salió de su CI, a través de un escáner comprometido | El escáner nunca ve credenciales de publicación; nada de tokens de larga duración; todo fijado por hash | Buscador: [Snyk](https://snyk.io/articles/poisoned-security-scanner-backdooring-litellm), [incidencia](https://github.com/BerriAI/litellm/issues/24518) |
| CVE-2026-42208: inyección SQL al comprobar la clave de API, sin autenticar. Hubo ataques dirigidos unas 36 horas después de indexarse | El camino de autenticación es el código más expuesto: sin SQL a mano y con pruebas adversarias | Buscador: [aviso](https://github.com/BerriAI/litellm/security/advisories/GHSA-r75f-5x8p-qvmc), [Sysdig](https://sysdig.com/blog/litellm-cve-2026-42208-exploitation/) |
| La primera página de sus avisos publicados tiene 40, 27 de ellos del 16 al 18 de diciembre | Los patrones y su defensa, en [seguridad](seguridad.md#lecciones-de-avisos-ajenos) | Leído: [avisos](https://github.com/BerriAI/litellm/security/advisories) |

Muchos avisos también indican un proyecto que busca y publica sus fallos. No prueba que KronLLM vaya a tener menos: prueba dónde mirar.

## Qué hay ya en el ecosistema

| Proyecto | Qué tiene | Qué aporta a KronLLM |
|---|---|---|
| **KronIAM** 1.0.1 | Proveedor OpenID Connect en Django, una imagen, consola con KDS, cifrado, copia y CI con SBOM | Modelo de producto y de repositorio. Hoy da identidad a personas; las cuentas de servicio son su etapa E6, sin hacer |
| **KronCode** | Gateway de inferencia propio sobre `httpx`, con adaptadores de OpenAI, Anthropic y Gemini | Descartó LiteLLM y prohíbe pasar en silencio de un modelo local a uno remoto. KronLLM conserva las dos reglas |
| **KronDocs** | `model_factory.py`: Groq, Ollama y compatibles, con cifrado de claves y control SSRF propios | Es lo que KronLLM debe hacer innecesario |
| **KronFlow** | Cliente de Groq con la dirección fija en el código y tabla de precios propia | Primer candidato a consumidor: una sola llamada que cambiar |
| **KronDesignSystem** | 0.1.0-alpha.1, con 10 marcas registradas | Falta registrar `kronllm` |
| **Agnara** 1.0.4 | Runtime de capacidades para agentes, Python 3.14 | Consumidor por HTTP. KronLLM no depende de ella |

KronRAG y KronLearn no están en la carpeta del ecosistema: no se ha revisado su código. Se integrarán por el mismo contrato HTTP.

## Límites de esta investigación

- No se instaló ni ejecutó ninguna de las plataformas comparadas.
- Se intentó medir Django frente a Starlette como proxy de streaming. **El resultado se descartó:** el equipo tenía otros contenedores consumiendo CPU y la prueba tuvo fallos propios. La comparación es el spike [T0-05](../ROADMAP.md#e0-cimientos).
- Un titular de BleepingComputer apunta a otro paquete comprometido de LiteLLM, posterior al de marzo. No se pudo abrir ni confirmar.
- Los precios no se compararon: cambian y se cargarán con fecha y origen.
