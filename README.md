# KronLLM by BLANDSKRON

**Gateway de modelos de lenguaje, open source y autohospedable.** Una sola API para tus aplicaciones y agentes, con modelos de cualquier proveedor o en tu propio equipo, y con permisos, presupuestos y métricas en el mismo sitio.

> **Estado: en construcción. Todavía no hay nada que instalar.** Este repositorio contiene el diseño, las herramientas de desarrollo y el [roadmap](ROADMAP.md). La primera versión utilizable será la 0.1. La [imagen `0.0.0`](https://hub.docker.com/r/blandskron/kronllm) de Docker Hub es solo una muestra: responde a `--version` y `--help`.

## Qué resuelve

Cada aplicación que usa modelos acaba repitiendo lo mismo: guardar la credencial del proveedor, reintentar, cambiar de modelo, contar el gasto y decidir quién puede usar qué. KronLLM lo hace una vez, fuera de la aplicación.

```mermaid
flowchart LR
  A[Tus aplicaciones y agentes] -->|"una API, una clave"| K[KronLLM]
  K --> O[OpenAI, Anthropic, Gemini…]
  K --> L[Ollama, vLLM, LM Studio…]
```

Una aplicación usará el SDK de OpenAI de su lenguaje y cambiará dos valores:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8070/v1", api_key="kllm_…")
client.chat.completions.create(
    model="asistente",  # un alias: el modelo real se elige en KronLLM
    messages=[{"role": "user", "content": "Hola"}],
)
```

## Principios

- **Un contenedor para empezar.** PostgreSQL y Valkey, solo cuando hagan falta.
- **Nada en silencio.** Si un parámetro se omite, un modelo cambia o un costo se desconoce, se dice.
- **Tus datos no salen sin permiso.** Un modelo local nunca pasa a uno externo por su cuenta, y los prompts no se guardan por defecto.
- **La seguridad no es de pago.** Permisos, auditoría y presupuestos van en el producto.
- **Independiente.** Funciona sin KronIAM ni ningún otro producto del ecosistema.

No es un framework de agentes, un RAG ni un lugar para la lógica de negocio.

## Versiones previstas

| Versión | Añade |
|---|---|
| 0.1 | Instalar, registrar un proveedor, crear una clave y conversar con streaming |
| 0.2 | Más proveedores, herramientas, JSON Schema e imágenes |
| 0.3 | Fallback, balanceo, cortes y límites |
| 0.4 | Organizaciones, OpenID Connect, presupuestos y panel de consumo |
| 0.5 | Réplicas, métricas, trazas y Kubernetes |
| **1.0** | Contrato estable |
| 1.x | Bedrock, Vertex y Responses; prompts y evaluaciones; guardrails; audio, imágenes y lotes; caché |

El detalle, con criterios de aceptación, está en el [roadmap](ROADMAP.md).

## Documentación

| Documento | Responde a |
|---|---|
| [Roadmap](ROADMAP.md) | ¿Qué se hace, en qué orden y cuándo se da por terminado? |
| [Arquitectura](docs/arquitectura.md) | ¿Cómo se organiza y qué contratos ofrece? |
| [Decisiones](docs/decisiones.md) | ¿Por qué así, qué se descartó y qué falta decidir? |
| [Seguridad](docs/seguridad.md) | ¿Qué amenazas se consideran y qué no se resuelve? |
| [Investigación](docs/investigacion.md) | ¿Qué hacen LiteLLM, OpenRouter, Portkey y otros? |
| [Contribuir](CONTRIBUTING.md) · [reglas para agentes](AGENTS.md) | ¿Cómo se cambia? |

## Licencia

[Apache-2.0](LICENSE). Se ofrece tal cual, sin garantías. KronLLM no trae credenciales de ningún proveedor: cada instalación pone las suyas y responde de su uso y de su gasto. Los nombres y logotipos de BLANDSKRON y KronLLM quedan fuera de la licencia ([NOTICE](NOTICE)).
