# Registro de cambios

Versiones `MAYOR.MENOR.PARCHE`. Hasta la 1.0, una versión menor puede romper el contrato; se dirá aquí.

## Sin publicar

- Configuración por entorno, clave maestra con rotación y cifrado de lo guardado. Ninguna función lo usa todavía.
- Base de datos en SQLite o PostgreSQL, con una organización y un proyecto por defecto.

## 0.0.0 - 2026-12-23

Imagen de muestra en Docker Hub, `amd64` y `arm64`: solo responde a `--version` y `--help`.

- Investigación de plataformas, arquitectura, decisiones, modelo de amenazas y roadmap.
- Herramientas de desarrollo, reglas entre módulos, CI e imagen de prueba. Ninguna función todavía.
- Modelo canónico y su traducción a Chat Completions, Anthropic Messages y Gemini. Aún no envía peticiones.
