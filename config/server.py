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
