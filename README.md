# KronLLM by BLANDSKRON

**Una sola puerta a los modelos de lenguaje para todos tus proyectos.** Open source, en tu propio servidor. Tu aplicación habla con KronLLM, y tú decides qué modelo responde: OpenAI, Groq, Ollama en tu equipo o cualquiera compatible.

> **En construcción.** Ya funciona [desde este repositorio](docs/integrar.md#1-poner-en-marcha-kronllm), para probarlo en tu equipo, y solo se ha comprobado con proveedores simulados. La [imagen `0.0.0`](https://hub.docker.com/r/blandskron/kronllm) es una muestra que solo responde a `--version` y `--help`. La primera versión útil será la [0.1](ROADMAP.md#e1-un-agente-lo-integra).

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

Funciona con el SDK de OpenAI para Python, y está pensado para el de cualquier lenguaje, cambiando tres valores:

```python
client = OpenAI(base_url="http://localhost:8070/v1", api_key="kllm_…")
client.chat.completions.create(model="asistente", messages=[{"role": "user", "content": "Hola"}])
```

`asistente` es un alias: el modelo real se elige en KronLLM.

## Qué puedes hacer hoy

- **Probarlo en tu equipo,** desde este repositorio y sin programar: un archivo dice qué proveedores y modelos usas, y `docker compose up` lo pone en marcha, con su copia de seguridad.
- **Saber qué se gasta.** `kronllm usage` suma los tokens por alias, clave o proveedor, y `kronllm audit` dice qué se ha cambiado.
- **Dejar tu proyecto preparado.** Con el [manual](docs/integrar.md), un agente reúne tus llamadas a modelos en tres variables. Pasar a KronLLM es cambiar sus valores.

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
| Saber qué ha cambiado | [Registro de cambios](CHANGELOG.md) |
| Cambiar KronLLM | [AGENTS](AGENTS.md) |
| Entenderlo por dentro, y por qué es así | [Arquitectura](docs/arquitectura.md) |
| Saber qué protege y avisar de un fallo | [Seguridad](SECURITY.md) |

## Licencia

[Apache-2.0](LICENSE), sin garantías. Cada instalación pone sus credenciales y responde de su gasto. Los nombres y logotipos de BLANDSKRON y KronLLM quedan fuera de la licencia ([NOTICE](NOTICE)).
