"""Los ajustes reales, con SQLite temporal o el PostgreSQL de ``KRONLLM_TEST_DATABASE_URL``."""

import os
import tempfile
from unittest import mock

_environment = {name: value for name, value in os.environ.items() if name[:8] != "KRONLLM_"}
_environment["KRONLLM_DATA_DIR"] = tempfile.gettempdir()
if _url := os.environ.get("KRONLLM_TEST_DATABASE_URL"):
    _environment["KRONLLM_DATABASE_URL"] = _url

with mock.patch.dict(os.environ, _environment, clear=True):
    from config.settings import *
