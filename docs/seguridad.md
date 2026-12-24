# Seguridad y modelo de amenazas

Estado: `PROPUESTA`. Describe controles **previstos**, con la etapa en que llegan; **Hecho** marca lo que ya tiene código y prueba; de A-14 existe la parte que no publica ([prueba](../tests/test_supply_chain.py)). Para avisar de un fallo, [SECURITY.md](../SECURITY.md).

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

| ID | Amenaza | Control previsto | Etapa |
|---|---|---|---|
| A-01 | Robo de credenciales desde la base o una copia | Cifrado con clave maestra aparte y contexto por fila ([ADR-13](decisiones.md#adr-13)). Una credencial no se vuelve a mostrar. **Hecho** el [cifrado](../tests/test_core.py); falta usarlo | 0.1 |
| A-02 | Fuga por registros, errores, trazas o depuración | Tipo «secreto» que no se imprime; error del proveedor traducido; prueba que siembra un secreto y lo busca en toda salida. **Hecho** que un nombre de campo o código ajeno no se repita ([prueba](../tests/test_canonical.py)) | 0.1 |
| A-03 | Inyección SQL u omisión de la autenticación | Solo ORM en el camino de acceso; clave buscada en la instantánea por prefijo y hash comparado en tiempo constante; fuzzing de cabeceras | 0.1 |
| A-04 | SSRF por la dirección de un proveedor | La fija un administrador. Sin redirecciones, IP resuelta y fijada en la conexión, metadatos de nube y enlace local siempre bloqueados. Redes privadas, solo si las autoriza el propietario de la instancia | 0.1 |
| A-05 | Destino, credencial o política en la petición | Lista cerrada de campos ([ADR-19](decisiones.md#adr-19)) | 0.1 |
| A-06 | Interpretar dos veces el mismo cuerpo de forma distinta | Se analiza una vez y todo decide sobre el resultado. Solo `application/json`, sin claves repetidas | 0.1 |
| A-07 | Leer o usar datos de otra organización | Consultas siempre acotadas; prueba de cruce que recorre todas las rutas con otra organización. **Hecho** lo primero ([pruebas](../tests/test_tenancy.py)); aún no hay rutas | 0.1 base, 0.4 completa |
| A-08 | Usar un modelo no permitido mediante alias o fallback | Permiso comprobado en cada destino; `/v1/models` enseña lo mismo que se puede usar | 0.1 base, 0.3 completa |
| A-09 | Gasto sin límite, por abuso o error | Límites de tamaño, tokens, ritmo y concurrencia; reserva previa; reintentos acotados | 0.3 y 0.4 |
| A-10 | Falsear el consumo | Costo y tokens nunca se aceptan de la petición; el identificador de usuario es informativo | 0.1 |
| A-11 | Datos locales que salen a un proveedor externo | Frontera de datos ([ADR-10](decisiones.md#adr-10)) | 0.3 |
| A-12 | Escalar de organización a plataforma | Nadie concede permisos que no tiene; los roles de plataforma no llegan de fuera | 0.4 |
| A-13 | Apropiarse de la instancia al arrancar | Sin usuario ni contraseña por defecto; código de un uso; un solo propietario aunque haya intentos simultáneos. **Hecho** en servicios y terminal ([pruebas](../tests/test_installation.py)); falta la pantalla | 0.1 |
| A-24 | Adivinar la contraseña o robar la sesión de la consola | Límite por cuenta y por dirección; misma respuesta exista o no la cuenta; identificador nuevo al entrar; caducidad fija; cookie sin acceso desde scripts. **Hecho** ([pruebas](../tests/test_access.py)) | 0.1 |
| A-14 | Dependencia, escáner o acción de CI maliciosa | Fijado por hash, digest y SHA; el escáner corre sin credenciales; publicación aparte, con identidad efímera y procedencia firmada | 0.0 |
| A-15 | Caché que devuelve la respuesta de otro | Sin caché hasta la 1.5. Clave con organización, proyecto, permisos y parámetros; desactivada por defecto | 1.5 |
| A-16 | Respuesta del modelo que ejecuta código en la consola | El playground la muestra como texto; CSP sin scripts en línea | 0.4 |
| A-17 | Respuesta del proveedor que agota memoria o tiempo | Tamaño, duración e inactividad máximos en cada stream | 0.1 |
| A-18 | Repudio de un cambio administrativo | Auditoría de solo inserción en la misma transacción. Quien administra la base puede alterarla: se ofrece exportación | 0.1 base, 0.4 completa |
| A-19 | Confundir a un modelo con un permiso | Ni un modelo ni un prompt conceden permisos | Siempre |
| A-20 | Adaptador externo malicioso | Es código con acceso total: solo en una imagen derivada, nunca desde la consola | 0.2 |
| A-21 | Un proyecto rebaja la protección de su organización | Suelo que solo se endurece ([ADR-21](decisiones.md#adr-21)) | 0.4 base, 1.3 guardrails |
| A-22 | Dejar sin servicio a otros abriendo un corte a propósito | Un corte común exige fallos de varias claves ([cortes](arquitectura.md#cortes)) | 0.3 |
| A-23 | Una respuesta que saca datos por una dirección o una imagen | Dominios permitidos en la salida (T9-08). Hasta entonces, la aplicación no debe cargar direcciones de un modelo | 1.3 |

## Lecciones de avisos ajenos

Agrupa los patrones de los [avisos publicados de LiteLLM](https://github.com/BerriAI/litellm/security/advisories), leídos por su título el 2026-12-23. Cada fila es una regla y una prueba que debe existir.

| Patrón observado | Regla en KronLLM | Prueba |
|---|---|---|
| Dirección, credencial o configuración del proveedor en la petición | No existe ese campo | Enviar cada campo de configuración conocido; ninguno cambia el destino |
| Inyección SQL en la comprobación de la clave y en el registro de fallos | Los datos de un intento fallido también son hostiles | Fuzzing con y sin autenticación |
| `Content-Type` con otras mayúsculas evita los controles | Un análisis, un tipo admitido | Variantes de cabecera |
| Fallbacks que llevan a modelos no permitidos | Permiso en cada destino | Matriz de clave × alias × destino |
| Caché de respuestas compartida entre equipos | Aislamiento en la clave de caché | Misma petición desde dos proyectos |
| Consumo falseado con metadatos | El costo no se acepta de fuera | Metadatos con costo y tokens |
| Listados y métricas que enseñan lo ajeno | Listar exige el mismo permiso que usar | Cruce en cada listado |
| Redirecciones hacia la red interna | No se siguen | Proveedor simulado que redirige |
| Rutas de paso que aceptan peticiones sin autenticar | No hay rutas de paso | Toda ruta sin clasificar rompe la suite |
| Controles que desaparecen con `python -O` | Ninguna regla usa `assert` | Regla de análisis estático |
| Guardrails con código propio que escapa | No se ejecuta código de usuarios | — |
| Una clave reutilizada para fines distintos | Clave derivada por propósito | Un cifrado movido no se abre |

## OWASP GenAI LLM Top 10 (2026)

| Riesgo | Qué hace KronLLM | Qué sigue siendo de la aplicación |
|---|---|---|
| LLM01 Prompt Injection | Detección opcional, desde 1.3 | Separar instrucciones y datos; no dar poder al modelo |
| LLM02 Sensitive Information Disclosure | No guardar contenido; frontera de datos; anonimización opcional en 1.3 | No enviar lo que no haga falta |
| LLM03 Excessive Agency | No ejecuta herramientas. Desde 1.3 puede limitar cuáles se ofrecen | Aprobar y limitar las acciones |
| LLM04 Supply Chain | A-14 y A-20 | Elegir modelos y proveedores |
| LLM05 Data and Model Poisoning | Fuera: no entrena | Todo |
| LLM06 Unbounded Consumption | A-09, completo en 0.4 | Límites por usuario final |
| LLM07 Misinformation | Evaluaciones, en 1.2; citas comprobadas y respaldo opcionales, en 1.3 | Verificar las respuestas |
| LLM08 Hidden Context Exposure | No guarda ni registra instrucciones de sistema por defecto | No poner secretos en el prompt |
| LLM09 Vector and Embedding Weaknesses | Aísla la caché semántica, en 1.5 | Permisos del RAG |
| LLM10 Improper Output Handling | A-16; valida JSON Schema en 1.3 | Tratar la salida como entrada hostil |

## Guardrails

Llegan en la 1.3 y son **una capa más, no una garantía**: una detección de inyección deja pasar ataques y bloquea textos legítimos. Por eso la autorización, los presupuestos y la frontera de datos no dependen de ellos. Cada regla publicará su tasa de aciertos y errores sobre un conjunto conocido, y bloqueará si falla, salvo que se declare lo contrario ([ADR-21](decisiones.md#adr-21)).

## Límites que no se resuelven

- Quien controla el servidor o la clave maestra lo ve todo.
- El proveedor recibe el contenido y aplica sus propias políticas.
- Sin OpenID Connect no hay segundo factor en la consola ([ADR-15](decisiones.md#adr-15)).
- Quien conozca el correo del propietario puede bloquearle la entrada 15 minutos a base de fallos. `kronllm recover-owner` la desbloquea.
- Quien lea la base puede usar las sesiones abiertas: se guardan sin cifrar, como hace Django.
- KronLLM está pensado para una red privada o tras un proxy con TLS, no para exponer la consola a Internet.
- Ninguna persona ajena al proyecto ha revisado este diseño.
