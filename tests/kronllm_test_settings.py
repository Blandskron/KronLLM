"""Los ajustes reales, con SQLite temporal o el PostgreSQL de ``KRONLLM_TEST_DATABASE_URL``."""

import os
import tempfile
from pathlib import Path
from unittest import mock

from core import master_key, settings

# Una carpeta por ejecución, que se borra al terminar: varias suites pueden ir a la vez.
_folder = tempfile.TemporaryDirectory(prefix="kronllm-", ignore_cleanup_errors=True)
_environment = {name: value for name, value in os.environ.items() if name[:8] != "KRONLLM_"}
_environment["KRONLLM_DATA_DIR"] = _folder.name
if _url := os.environ.get("KRONLLM_TEST_DATABASE_URL"):
    _environment["KRONLLM_DATABASE_URL"] = _url
master_key.create(settings.load(_environment))

with mock.patch.dict(os.environ, _environment, clear=True):
    from config.settings import *

PASSWORD_HASHERS = ["hashers.FastScrypt"]
ROOT_URLCONF = ""  # cada prueba con páginas trae las suyas
if not _url:
    # En archivo, como en producción: en memoria, dos hilos no compiten de verdad por escribir.
    DATABASES["default"]["TEST"] = {"NAME": Path(_folder.name) / "test.sqlite3"}
