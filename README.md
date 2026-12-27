# KronLLM by BLANDSKRON

**Una sola puerta a los modelos de lenguaje para todos tus proyectos.** Open source, en tu propio servidor. Tu aplicación habla con KronLLM, y tú decides qué modelo responde: OpenAI, Groq, Ollama en tu equipo o cualquiera compatible.

> **En construcción: todavía no se puede usar.** El servidor ya funciona en este repositorio, pero falta la orden para registrar un proveedor, que es la siguiente tarea. La [imagen `0.0.0`](https://hub.docker.com/r/blandskron/kronllm) es una muestra que solo responde a `--version` y `--help`. La primera versión útil será la [0.1](ROADMAP.md#e1-un-agente-lo-integra).

## La idea

1. Descargas la imagen, o clonas este repositorio.
2. Le dices a tu agente: **«integra KronLLM en este proyecto, siguiendo `docs/integrar.md`»**.
3. Tu aplicación responde. Cambiar de modelo ya no toca su código.

```mermaid
flowchart LR
  A[Tus proyectos] -->|"una dirección, una clave"| K[KronLLM]
  K --> O[OpenAI, Groq, Anthropic, Gemini…]
  K --> L[Ollama, vLLM, LM Studio…]
```

Funcionará con el SDK de OpenAI de cualquier lenguaje, cambiando tres valores:

```python
client = OpenAI(base_url="http://localhost:8070/v1", api_key="kllm_…")
client.chat.completions.create(model="asistente", messages=[{"role": "user", "content": "Hola"}])
```

`asistente` es un alias: el modelo real se elige en KronLLM.

## Qué puedes hacer hoy

**Dejar tu proyecto preparado.** Con el [manual](docs/integrar.md), un agente reúne tus llamadas a modelos en tres variables y las prueba con Ollama o tu proveedor actual. Pasar después a KronLLM será cambiar sus valores.

## Por qué

- **La clave del proveedor, en un solo sitio,** cifrada, y no repartida por cada proyecto.
- **Un contenedor para empezar.** Nada más que instalar.
- **Nada en silencio.** Si algo no se admite, un modelo cambia o un costo se desconoce, se dice.
- **Tus datos no salen sin permiso.** Lo local no pasa a externo por su cuenta, y los prompts no se guardan.
- **Independiente.** Funciona sin ningún otro producto Kron. Sin funciones de pago.

No es un framework de agentes ni un RAG.

## Documentación

| Quieres | Lee |
|---|---|
| Conectar tu proyecto, tú o tu agente | [Integrar](docs/integrar.md) |
| Saber qué falta y en qué orden | [Roadmap](ROADMAP.md) |
| Cambiar KronLLM | [AGENTS](AGENTS.md) y [CONTRIBUTING](CONTRIBUTING.md) |
| Entenderlo por dentro | [Arquitectura](docs/arquitectura.md) y [decisiones](docs/decisiones.md) |
| Saber qué protege y avisar de un fallo | [Modelo de amenazas](docs/seguridad.md) y [SECURITY](SECURITY.md) |

## Licencia

[Apache-2.0](LICENSE), sin garantías. Cada instalación pone sus credenciales y responde de su gasto. Los nombres y logotipos de BLANDSKRON y KronLLM quedan fuera de la licencia ([NOTICE](NOTICE)).
