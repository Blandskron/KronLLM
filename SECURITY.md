# Seguridad

KronLLM está en construcción: la 0.1 solo se ha comprobado con proveedores simulados, la imagen `0.0.0` es una muestra sin funciones, y nada debe usarse en producción.

## Avisar de un fallo

**No abras una incidencia pública.** El canal será el [formulario privado de GitHub](https://github.com/Blandskron/KronLLM/security/advisories/new), que el propietario debe activar antes de publicar la 0.1 ([P-03](ROADMAP.md#pendientes-del-propietario)).

Cuenta la versión, cómo reproducirlo y qué permitiría hacer. No incluyas claves, prompts ni datos de personas reales. Lo mantiene una sola persona: no hay un plazo de respuesta garantizado.

Cuando exista una versión estable, la última recibirá correcciones; las anteriores tendrán que actualizarse. `latest` será para probar.

## Qué se protege

| Activo | Por qué importa |
|---|---|
| Credenciales de proveedores | Una sola instancia reúne las de toda la organización. Es el objetivo principal |
| Clave maestra | Abre todas las anteriores |
| Claves de API | Gastan dinero ajeno |
| Prompts y respuestas | Pueden llevar datos personales, código o secretos, aunque solo estén de paso |
| Presupuesto | Un abuso se convierte en factura |
| Configuración de rutas | Quien la cambia decide adónde van los datos |

## Fronteras de confianza

```mermaid
flowchart LR
  subgraph N["No confiable"]
    A[Aplicación con clave]
    U[Contenido de usuarios]
    P[Respuestas del proveedor]
  end
  subgraph I["Instancia"]
    G[Plano de datos]
    C[Plano de control]
    D[(Base y volumen)]
  end
  A --> G
  U --> A
  G --> P
  P --> G
  G --> D
  C --> D
  H[Administrador] --> C
```

Una aplicación con clave válida **no es de confianza**: puede estar comprometida o ser de otro cliente. La respuesta de un proveedor es entrada externa como cualquier otra. Un administrador de organización no lo es de la instancia.

## Amenazas y controles

**Hecho** marca lo que ya tiene código y prueba; lo demás está previsto, con la versión en que llega. De A-14 existe la parte que no publica, y la que publica solo la lanza el propietario a mano desde `main` ([prueba](tests/test_supply_chain.py)).

| ID | Amenaza | Control | Versión |
|---|---|---|---|
| A-01 | Robo de credenciales desde la base o una copia | Cifrado con clave maestra aparte y contexto por fila y dirección ([ADR-13](docs/arquitectura.md#adr-13)). Una credencial no se vuelve a mostrar. La copia no lleva la clave maestra. **Hecho** ([cifrado](tests/test_core.py), [credenciales y rotación](tests/test_catalog.py), [copia](tests/test_backup.py)) | 0.1 |
| A-02 | Fuga por registros, errores, trazas o depuración | Tipo «secreto» que no se imprime; error del proveedor traducido; prueba que siembra un secreto y lo busca en toda salida. **Hecho** que un nombre de campo o código ajeno no se repita ([prueba](tests/test_canonical.py)) y que ni la salida de red ni el envío enseñen credenciales, contenido o el texto de error del proveedor ([red](tests/test_net.py), [envío](tests/test_sending.py)). El registro solo escribe una lista cerrada de datos y no repite el texto de otra biblioteca ni el de una excepción. **Hecho** ([formato](tests/test_logs.py)), con la prueba que siembra secretos y contenido en cada sitio que puede escribir quien llama ([servidor](tests/test_server.py)) | 0.1 |
| A-03 | Inyección SQL u omisión de la autenticación | Solo ORM en el camino de acceso; clave buscada en la instantánea por prefijo y hash comparado en tiempo constante; fuzzing de cabeceras. **Hecha** la [comprobación de la clave](tests/test_keys.py) y que toda ruta la exija, también con cabeceras hostiles ([prueba](tests/test_server.py)); el fuzzing, no | 0.1 |
| A-04 | SSRF por la dirección de un proveedor | La fija un administrador. Sin redirecciones, IP resuelta y fijada en la conexión, metadatos de nube y enlace local siempre bloqueados. Redes privadas, solo si las autoriza quien instala. **Hecho** en la capa de red ([pruebas](tests/test_net.py)); la usan la prueba de conexión y el envío | 0.1 |
| A-05 | Destino, credencial o política en la petición | Lista cerrada de campos ([ADR-19](docs/arquitectura.md#adr-19)). **Hecho** ([pruebas](tests/test_server.py)) | 0.1 |
| A-06 | Interpretar dos veces el mismo cuerpo de forma distinta | Se analiza una vez y todo decide sobre el resultado. Solo `application/json`, sin claves repetidas. **Hecho** ([pruebas](tests/test_server.py)) | 0.1 |
| A-07 | Leer o usar datos de otra organización | Consultas siempre acotadas; prueba de cruce que recorre todas las rutas con otra organización. **Hecho** en las [consultas](tests/test_tenancy.py), en [`/v1`](tests/test_server.py) y, con dos organizaciones llenas, en todas las rutas y listados de la terminal ([prueba de cruce](tests/test_organizations.py)) | 0.1 base, 0.4 completa |
| A-08 | Usar un modelo no permitido mediante alias o fallback | Permiso comprobado en cada destino; `/v1/models` y cualquier listado enseñan lo mismo que se puede usar. **Hecho** con un destino por alias: una sola [decisión](tests/test_keys.py) para [usar y listar](tests/test_server.py) | 0.1 base, 0.3 completa |
| A-09 | Gasto sin límite, por abuso o error | Límites de tamaño, tokens, ritmo y concurrencia; reserva previa; reintentos acotados. **Hecho** el tamaño, y que los SDK no repitan por su cuenta lo que pudo cobrarse ([pruebas](tests/test_server.py)); el ritmo y la concurrencia ([pruebas](tests/test_pace.py)); los reintentos acotados ([pruebas](tests/test_retries.py)); la reserva previa por organización, proyecto y clave ([pruebas](tests/test_budgets.py)) | 0.1 tamaño, 0.3 y 0.4 lo demás |
| A-10 | Falsear el consumo | Costo y tokens nunca se aceptan de la petición; el identificador de usuario es informativo. **Hecho** con los tokens: los dice el proveedor y de quién son, la clave ([pruebas](tests/test_usage.py)). El costo se calcula con el precio declarado, nunca con lo que diga la petición ([pruebas](tests/test_prices.py)) | 0.1 tokens, 0.4 costo |
| A-11 | Datos locales que salen a un proveedor externo | Frontera de datos ([ADR-10](docs/arquitectura.md#adr-10)). **Hecho** con un destino por alias: una clave `--local` no llega a un proveedor `external` por ningún alias, ni lo ve al listar ([pruebas](tests/test_server.py)). Con varios destinos por alias, en la 0.3 | 0.2 |
| A-12 | Escalar de organización a plataforma | Nadie concede permisos que no tiene; los roles de plataforma no llegan de fuera. **Hecho** en la decisión y en los roles ([pruebas](tests/test_permissions.py)); la consola y la API de administración preguntan ahí ([pruebas](tests/test_api.py)); falta OIDC | 0.4 |
| A-13 | Apropiarse de la instancia al arrancar | Sin usuario ni contraseña por defecto; código de un uso; un solo propietario aunque haya intentos simultáneos. **Hecho** en servicios y terminal ([pruebas](tests/test_installation.py)); falta la pantalla | 0.1 |
| A-24 | Adivinar la contraseña o robar la sesión de la consola | Límite por cuenta y por dirección; misma respuesta exista o no la cuenta; identificador nuevo al entrar; caducidad fija; cookie sin acceso desde scripts. **Hecho** ([pruebas](tests/test_access.py)) | 0.1 |
| A-14 | Dependencia, escáner o acción de CI maliciosa | Fijado por hash, digest y SHA; el escáner corre sin credenciales; publicación aparte, con identidad efímera y procedencia firmada | 0.0 |
| A-15 | Caché que devuelve la respuesta de otro | Sin caché hasta después de la 1.0. Clave con organización, proyecto, permisos y parámetros; desactivada por defecto | 1.x |
| A-16 | Respuesta del modelo que ejecuta código en la consola | El playground la muestra como texto; CSP sin scripts en línea | 0.4 |
| A-17 | Respuesta del proveedor que agota memoria o tiempo | Tamaño, duración e inactividad máximos en cada stream. **Hecho** ([red](tests/test_net.py), [servidor](tests/test_server.py)) | 0.1 |
| A-18 | Repudio de un cambio administrativo | Auditoría de solo inserción en la misma transacción. Quien administra la base puede alterarla: `kronllm audit` la exporta. **Hecho** en todo cambio desde la terminal ([pruebas](tests/test_audit.py)), con «terminal»; desde la consola y la API de administración, con la cuenta ([pruebas](tests/test_api.py)), que la API también exporta con filtros | 0.1 base, 0.4 completa |
| A-19 | Confundir a un modelo con un permiso | Ni un modelo ni un prompt conceden permisos | Siempre |
| A-20 | Adaptador externo malicioso | Es código con acceso total: solo en una imagen derivada, nunca desde la consola | Siempre |
| A-21 | Un proyecto rebaja la protección de su organización | Mínimos que solo se endurecen. **Hecho** en modelos, frontera y tope de salida ([pruebas](tests/test_policy.py)) | 0.4 |
| A-22 | Dejar sin servicio a otros abriendo un corte a propósito | Un corte común exige fallos de varias claves ([cortes](docs/arquitectura.md#cortes)) | 0.3 |
| A-23 | Una respuesta que saca datos por una dirección o una imagen | Dominios permitidos en la salida. Hasta entonces, la aplicación no debe cargar direcciones de un modelo | 1.x |
| A-25 | Un agente que integra KronLLM filtra una clave en su respuesta, en el registro o en el repositorio | `keys create` escribe solo la clave, para redirigirla a un archivo (**hecho**, [prueba](tests/test_keys.py)); `kronllm.toml` dice dónde está cada credencial, rechaza la que se escriba dentro y no la repite en el error (**hecho**, [prueba](tests/test_declared.py)); el [manual](docs/integrar.md#4-reglas) lo prohíbe y lo comprueba al final | 0.1 |
| A-26 | Usar la API de administración con una credencial robada o sin cuenta | Token de una persona, de otra familia que las claves de aplicación, que caduca a los 90 días como mucho, se guarda como huella y se compara en tiempo constante; vale lo que su cuenta en cada petición. Sin sesión ni cookies, así que sin CSRF. **Hecho** ([pruebas](tests/test_api.py)) | 0.4 |

### Pruebas que debe haber

Salen de los fallos que se repiten en los [avisos de LiteLLM](https://github.com/BerriAI/litellm/security/advisories), leídos por su título el 2026-12-23:

- Enviar cada campo de configuración conocido: ninguno cambia el destino, la credencial ni el costo.
- Datos hostiles en la cabecera y en la clave, con y sin autenticación.
- Variantes de `Content-Type`: un análisis, un tipo admitido.
- Cada clave contra cada alias y cada destino, también en los listados.
- Un proveedor que redirige hacia la red interna.
- Toda ruta sin clasificar rompe la suite.
- Ninguna regla de seguridad usa `assert`: desaparece con `python -O`.

## Qué sigue siendo de la aplicación

KronLLM no hace seguro lo que se construye encima. Quedan de tu lado:

- Separar instrucciones y datos, y no dar a un modelo permisos que no daría a un desconocido.
- Aprobar y limitar lo que ejecutan las herramientas.
- No enviar datos ni secretos que no hagan falta.
- Tratar cada respuesta como entrada hostil, y comprobarla antes de usarla.

Los guardrails llegarán después de la 1.0 y serán **una capa más, no una garantía**: los permisos, el presupuesto y la frontera de datos no dependerán de ellos.

## Límites que no se resuelven

- Quien controla el servidor o la clave maestra lo ve todo.
- El proveedor recibe el contenido y aplica sus propias políticas.
- Sin OpenID Connect no hay segundo factor en la consola ([ADR-15](docs/arquitectura.md#adr-15)).
- Quien conozca el correo del propietario puede bloquearle la entrada 15 minutos a base de fallos. `kronllm recover-owner` la desbloquea.
- Quien lea la base puede usar las sesiones abiertas: se guardan sin cifrar, como hace Django.
- KronLLM está pensado para una red privada o tras un proxy con TLS, no para exponer la consola a Internet.
- Ninguna persona ajena al proyecto ha revisado este diseño.
