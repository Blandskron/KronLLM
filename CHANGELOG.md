# Registro de cambios

Versiones `MAYOR.MENOR.PARCHE`. Hasta la 1.0, una versión menor puede romper el contrato; se dirá aquí.

## Sin publicar

- [Manual de integración](docs/integrar.md) para agentes y personas. Hoy sirve para dejar un proyecto preparado.
- Roadmap nuevo: la 0.1 se instala y se integra sin pantalla, y los pilotos en KronLearn, KronDocs y KronFlow pasan a la 0.2. La consola, también.
- Documentación reducida: se retiran la investigación de plataformas y el detalle de lo posterior a la 1.0. Quedan en la historia de Git.
- `kronllm serve`: `/v1/models`, chat y embeddings como la API de OpenAI, con streaming, límites de tamaño y de tiempo, y errores con código propio. Falta la orden para registrar proveedores, y la imagen publicada todavía no lo trae.
- Configuración por entorno, clave maestra y cifrado de lo guardado.
- Salida de red protegida y `KRONLLM_PRIVATE_PROVIDERS`, para autorizar modelos en la red propia.
- Proveedores, credenciales cifradas y alias, con prueba de conexión, como servicios: la orden para darlos de alta llegará con `kronllm apply`.
- Claves de API con `kronllm keys create`, `list` y `revoke`: limitadas a unos alias, con caducidad y revocables.
- Envío de chat, herramientas y embeddings a OpenAI, Groq, Ollama y compatibles, con y sin streaming, probado con un servidor simulado. Lo que un proveedor ignoraría se rechaza antes de enviarlo.
- `kronllm rotate-master-key` cambia la clave maestra y vuelve a cifrar las credenciales.
- Base de datos en SQLite o PostgreSQL, con una organización y un proyecto por defecto.
- Órdenes `kronllm migrate`, `setup-code`, `create-owner` y `recover-owner`: preparar la instancia, crear a su propietario una sola vez y recuperar su acceso. Sesión con límite de intentos, aún sin pantalla.
- Una petición de chat con dos topes de salida distintos, un tope de cero, `temperature` o `top_p` fuera de rango, u opciones de streaming desconocidas se rechaza en vez de aceptarse.

## 0.0.0 - 2026-12-23

Imagen de muestra en Docker Hub, `amd64` y `arm64`: solo responde a `--version` y `--help`.

- Investigación de plataformas, arquitectura, decisiones, modelo de amenazas y roadmap.
- Herramientas de desarrollo, reglas entre módulos, CI e imagen de prueba. Ninguna función todavía.
- Modelo canónico y su traducción a Chat Completions, Anthropic Messages y Gemini. Aún no envía peticiones.
