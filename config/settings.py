"""Configuración de Django. Los valores vienen de ``core.settings``; aquí solo se traducen."""

import os
from typing import Any

from core.settings import Settings, load

KRONLLM = load(os.environ)


def _database(settings: Settings) -> dict[str, Any]:
    if (server := settings.postgresql) is None:
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": settings.data_dir / "kronllm.sqlite3",
            "OPTIONS": {
                "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
                "transaction_mode": "IMMEDIATE",
                "timeout": 20,  # segundos de espera si otro proceso está escribiendo
            },
        }
    return {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": server.host,
        "PORT": server.port,
        "NAME": server.name,
        "USER": server.user,
        "PASSWORD": server.password.reveal(),
        "OPTIONS": {"connect_timeout": "5", **server.options},
    }


# Sin SECRET_KEY a propósito: nada firma todavía, y Django falla si algo la pide. Saldrá de la
# clave maestra con las sesiones (T1-03).
DATABASES = {"default": _database(KRONLLM)}
INSTALLED_APPS = ["tenancy"]
MIDDLEWARE: list[str] = []
LANGUAGE_CODE = "es"
TIME_ZONE = "UTC"
USE_TZ = True
