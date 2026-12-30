# KronLLM by BLANDSKRON

**Una sola puerta a los modelos de lenguaje para todos tus proyectos, en tu propio servidor.** Tu aplicación habla con KronLLM con cualquier SDK de OpenAI, y tú decides qué modelo responde: OpenAI, Anthropic, Groq, Mistral, DeepSeek, Ollama en tu equipo o cualquiera compatible.

[Código](https://github.com/Blandskron/KronLLM) · [Manual](https://github.com/Blandskron/KronLLM/blob/main/docs/integrar.md) · [Registro de cambios](https://github.com/Blandskron/KronLLM/blob/main/CHANGELOG.md) · [Avisar de un fallo de seguridad](https://github.com/Blandskron/KronLLM/security/advisories/new)

## Probarlo

El [manual](https://github.com/Blandskron/KronLLM/blob/main/docs/integrar.md#1-poner-en-marcha-kronllm) lo pone en marcha con Compose, de un volumen vacío a la primera respuesta. Después, la consola está en `http://127.0.0.1:8070/` y las aplicaciones usan `http://127.0.0.1:8070/v1`.

## Qué trae

- **Alias:** la aplicación pide un nombre y KronLLM elige el destino, con reintentos, otro destino si uno falla y cortes por destino.
- **Claves por aplicación,** con ritmo, presupuesto mensual y avisos firmados.
- **Una frontera de datos:** lo que va a un modelo local no sale a uno externo sin decirlo.
- **Consumo y costo** por alias, clave y proyecto; métricas de Prometheus y trazas de OpenTelemetry, sin contenido.
- **Una imagen** para `amd64` y `arm64`, con su SBOM y la procedencia firmada, sin escritura fuera del volumen.

Licencia Apache-2.0. La marca KronLLM no está incluida en la licencia.
