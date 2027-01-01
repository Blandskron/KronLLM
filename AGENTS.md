# Cómo se cambia KronLLM

> Para agentes y personas. Si te han pedido **usarlo desde otro proyecto**, sigue [docs/integrar.md](docs/integrar.md).

**Estado:** en la [E1](ROADMAP.md#e1-un-agente-lo-integra). Hay modelo canónico y traducciones, cifrado, organización por defecto, propietario con su sesión, salida de red protegida, proveedores con su credencial y sus alias, claves de API, envío de chat, respuestas en JSON y embeddings a lo compatible con OpenAI, servidor, registros, sondas, auditoría y consumo por petición. Se instala sin programar, con `kronllm.toml`, `kronllm apply`, `doctor` y `serve`, o con el Compose del repositorio, que tiene copia y restauración. El [manual](docs/integrar.md) lo ejecuta la CI y lo escribe `kronllm guide`. **No hay** pantallas, y la imagen publicada no trae nada de esto. **Siguiente:** T1-11.

**Dónde mirar:** qué falta, en el [roadmap](ROADMAP.md); cómo encaja y por qué, en la [arquitectura](docs/arquitectura.md); qué se protege, en [seguridad](SECURITY.md). **Un fallo de seguridad no va en una incidencia ni en un pull request.**

## Trabajo

1. Una tarea del [roadmap](ROADMAP.md) por vez, con sus dependencias hechas. Termina cuando cumple sus criterios y los [quality gates](ROADMAP.md#quality-gates), no cuando compila.
2. Para apartarte de una decisión, cámbiala en las [decisiones](docs/arquitectura.md#decisiones) con el motivo, en el mismo cambio.
3. No llames implementado, validado o seguro a algo sin código o prueba enlazados. Un proveedor simulado no es una integración real: dilo.
4. Ramas y commits, como dice [más abajo](#ramas-y-pull-requests). Nadie sube directamente a `main` ni a `develop`.
5. No publiques imágenes ni versiones, ni cambies otros repositorios, sin autorización del propietario.
6. Comprueba en la documentación oficial cada dato de un proveedor (parámetros, precios, límites) y anota su fecha. No lo escribas de memoria.
7. Un documento por propósito, los de la tabla del [README](README.md#documentación). No añadas otro si cabe en uno existente. Al terminar una tarea, quítala del roadmap, apúntala en `CHANGELOG.md` y actualiza su documento.
8. Lo que cambie para quien integra se cambia también en [docs/integrar.md](docs/integrar.md), que solo dice lo que funciona hoy.

## Ramas y pull requests

Estándar Git Flow de Blandskron, BLK-ENG-001 v1.0, igual que KronIAM.

| Rama | Qué es | Qué recibe |
|---|---|---|
| `main` | Lo entregable | Un PR desde `develop`, o desde `hotfix/` si es urgente. Merge |
| `develop` | Donde se integra el trabajo | Un PR desde una rama de tarea. Squash |
| De tarea | Un cambio pequeño, que se integra en el día | Tus commits. Se borra al integrarla |

- **Nombre:** `tipo/id-descripcion`, en minúsculas ASCII, como `feature/t1-14-apply`. Tipos: `feature`, `fix`, `hotfix`, `docs`, `refactor`, `test`, `chore`, `ci`, `perf`, `security` y `spike`.
- **Commits y título del PR:** [Conventional Commits](https://www.conventionalcommits.org/es/v1.0.0/), como `feat(routing): respetar retry-after`. Lo incompatible lleva `!`.
- **El PR** enlaza la tarea o la incidencia, dice qué queda fuera y cuenta qué se ha ejecutado de verdad y qué no.
- **Deshacer:** `git revert` en una rama nueva. Nunca `reset` ni `push --force` en `main` o `develop`.
- **Un solo mantenedor:** nadie independiente aprueba los cambios, y no se finge esa revisión. Las ramas aún no están protegidas ([P-03](ROADMAP.md#pendientes-del-propietario)).
- **Versiones** `MAYOR.MENOR.PARCHE`. Hasta la 1.0, una menor puede romper el contrato y el `CHANGELOG` lo dirá.
- Lo que aportes se publica con la licencia [Apache-2.0](LICENSE) del proyecto.

## Reglas que no se rompen

**Alcance**

- KronLLM transporta llamadas a herramientas; no las ejecuta. Sin agentes, RAG ni lógica de negocio.
- Lo opcional nace apagado. El núcleo funciona sin KronIAM, Agnara, Redis ni ningún proveedor concreto.

**Código**

- `core`, `protocol`, `providers` y `routing` no importan Django ni FastAPI ([reglas](tests/architecture.py)). Un adaptador no conoce organizaciones, claves ni la base de datos.
- Un proveedor nuevo no cambia el núcleo. Si lo exige, el contrato del adaptador está mal: corrígelo primero.
- Solo el núcleo envía peticiones y reintenta. Nunca un adaptador.
- Consola y API llaman a los mismos servicios; ninguna escribe modelos.
- Toda fila de cliente lleva `organization` y se consulta acotada.
- Los importes son `Decimal`. Un costo desconocido no es cero.

**Seguridad**

- La petición no elige dirección, credencial ni política. Sin passthrough genérico.
- El permiso se comprueba en cada destino, también en los de fallback, y al listar.
- Ninguna credencial, clave, prompt ni respuesta aparece en registros, trazas, errores o pruebas. Un dato nuevo en el registro se añade a `Facts` ([core/logs.py](core/logs.py)), y nunca es texto que elija quien llama.
- Todo cambio administrativo llama a `audit.services.record` en su misma transacción, y su prueba va en [tests/test_audit.py](tests/test_audit.py).
- Un modelo local no pasa a uno externo salvo que el alias lo declare.
- Nada se reintenta después de enviar contenido al cliente, ni cuando pudo cobrarse.
- Toda salida de red pasa por [core/net.py](core/net.py). Ningún otro archivo importa `socket`, `ssl` ni un cliente HTTP.
- Ninguna regla de seguridad usa `assert`. Sin usuarios, claves ni secretos por defecto.
- Criptografía y protocolos, solo con bibliotecas establecidas.
- Ni un modelo ni un prompt conceden permisos. Un guardrail es una capa más.

**Dependencias y CI**

- Versiones fijadas con hash; imágenes por digest; acciones por SHA.
- El escáner de vulnerabilidades no comparte trabajo con credenciales de publicación.
- Una dependencia nueva se justifica en el pull request: qué evita escribir y qué arrastra.

## Comandos

Requieren [uv](https://docs.astral.sh/uv/), que instala Python 3.14 si falta.

```bash
uv sync                        # entorno con las versiones bloqueadas
uv run pytest
uv run ruff format && uv run ruff check && uv run mypy
KRONLLM_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1/postgres uv run pytest   # en PostgreSQL
uv run --group contract pytest tests/test_contract.py   # con los SDK oficiales; sin red externa

# Imagen, con Docker en marcha. No publica nada.
uv run python deploy/build_image.py
KRONLLM_TEST_IMAGE=kronllm:<versión> uv run pytest tests/test_image.py
uv run python deploy/check_image.py kronllm:<versión>
```

- **Un proveedor nuevo** compatible con OpenAI es un perfil con sus diferencias y su prueba; si no lo es, un [adaptador](docs/arquitectura.md#proveedores). Con enlaces a su documentación oficial con fecha y respuestas grabadas sin datos de tu cuenta.
- **Un módulo nuevo** se añade en `pyproject.toml` y en `.dockerignore`; sus reglas ya están en [tests/architecture.py](tests/architecture.py) y en la tabla de la [arquitectura](docs/arquitectura.md#módulos), que deben coincidir. **Un paquete externo**, en `EXTERNAL`, solo para el módulo que lo usa.
- **Una tabla nueva** hereda de `OrganizationOwned` o se justifica en `PLATFORM` ([pruebas](tests/test_tenancy.py)). Su migración: `python -m django makemigrations`, con `DJANGO_SETTINGS_MODULE=kronllm_test_settings` y `tests` en `PYTHONPATH`.
- **El proveedor simulado** es la *fixture* `upstream` ([tests/upstream.py](tests/upstream.py)): respuestas, herramientas, embeddings, streaming, 429, 5xx, cortes, lentitud y respuestas sin fin. El servidor real, en un puerto local, es `serve` ([tests/serving.py](tests/serving.py)).
- **Traducir nunca pierde en silencio:** lo que no cabe se añade a `Losses` y a la [tabla](docs/arquitectura.md#modelo-canónico). Los ejemplos de [tests/published](tests/published) son los que publica cada proveedor; no se editan.
- **Los documentos se prueban:** enlaces, tareas citadas, dependencias del roadmap y campos del manual.

## Estilo

Documentación en español, directa y sin promesas. Código, API y mensajes de commit siguen las convenciones de KronIAM.
