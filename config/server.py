"""Cómo se sirve la aplicación. Aparte, para que las pruebas usen exactamente lo mismo."""

from typing import Any

import uvicorn


def listen(app: Any, host: str, port: int) -> uvicorn.Config:
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        http="h11",
        ws="none",
        lifespan="on",
        # Su registro de accesos copia la dirección entera, también una clave puesta ahí por error.
        # El nuestro es ``gateway.journal``; el formato de todos lo pone ``core.logs``.
        access_log=False,
        log_config=None,
        log_level="warning",
        server_header=False,
        # Quien llama no dice desde dónde: esas cabeceras las escribe cualquiera.
        proxy_headers=False,
        # Más de lo que guardan una conexión los clientes corrientes: que la cierren ellos.
        timeout_keep_alive=75,
        # Docker espera 10 segundos antes de matar.
        timeout_graceful_shutdown=8,
    )


# Del plano de datos (FastAPI). Lo demás, si hay consola, es suyo (Django).
DATA = ("/v1/", "/health/", "/metrics")


def is_data(path: str) -> bool:
    return path == "/v1" or path.startswith(DATA)


def compose(data: Any | None, console: Any) -> Any:
    """Una sola aplicación ASGI con los papeles pedidos. El ciclo de vida es del plano de datos:
    Django no lo usa. Sin plano de datos, la consola responde también a las sondas."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            if data is not None:
                await data(scope, receive, send)
                return
            await receive()  # lifespan.startup
            await send({"type": "lifespan.startup.complete"})
            await receive()  # lifespan.shutdown
            await send({"type": "lifespan.shutdown.complete"})
            return
        if data is not None and (console is None or is_data(scope.get("path", ""))):
            await data(scope, receive, send)
        else:
            await console(scope, receive, send)

    return app
