# Cómo se cambia KronLLM

Sigue el estándar Git Flow de Blandskron, BLK-ENG-001 v1.0, igual que KronIAM. Las reglas del código están en [AGENTS.md](AGENTS.md).

**Un fallo de seguridad no va en una incidencia ni en un pull request:** lee [SECURITY.md](SECURITY.md).

> `develop` y las protecciones de rama todavía no existen: las crea la tarea T0-03, con autorización del propietario ([P-03](docs/decisiones.md#pendientes-del-propietario)).

## El camino de un cambio

| Rama | Qué es | Qué recibe |
|---|---|---|
| `main` | Lo entregable | Un PR desde `develop`, o desde `hotfix/` si es urgente. Merge |
| `develop` | Donde se integra el trabajo | Un PR desde una rama de tarea. Squash |
| De tarea | Un cambio pequeño, que se integra en el día | Tus commits |

- **Nombre:** `tipo/id-descripcion`, en minúsculas ASCII, como `feature/t1-07-claves-api`. Tipos: `feature`, `fix`, `hotfix`, `docs`, `refactor`, `test`, `chore`, `ci`, `perf`, `security` y `spike`.
- **Commits y título del PR:** [Conventional Commits](https://www.conventionalcommits.org/es/v1.0.0/), como `feat(routing): respetar retry-after`. Lo incompatible lleva `!`.
- **Deshacer:** `git revert` en una rama nueva. Nunca `reset` ni `push --force` en `main` o `develop`.

## Antes de abrir el pull request

1. Enlaza la tarea del [roadmap](ROADMAP.md) o la incidencia, y di qué queda fuera.
2. Cada criterio de aceptación tiene su prueba.
3. Cuenta qué has ejecutado de verdad y qué no.
4. Sin secretos ni datos personales, tampoco en pruebas o capturas.

## Añadir un proveedor

Si es compatible con OpenAI, basta un perfil con sus diferencias y su prueba de contrato. Si no, un adaptador; el contrato está en la [arquitectura](docs/arquitectura.md#proveedores). En los dos casos: enlaces a su documentación oficial con fecha, respuestas grabadas **sin datos de tu cuenta** y ningún cambio en el núcleo.

## Versiones

`MAYOR.MENOR.PARCHE`. Hasta la 1.0, una versión menor puede romper el contrato y el `CHANGELOG` lo dirá. Publicar una versión estable lo autoriza el propietario.

**Perfil A:** hay un solo mantenedor, así que nadie independiente aprueba los cambios. No se finge esa revisión.

Lo que aportes se publica con la licencia [Apache-2.0](LICENSE) del proyecto.
