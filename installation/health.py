"""Lo que ``/health/ready`` mira: si esta instancia puede trabajar, no si lo hacen los demás."""

from django.conf import settings
from django.db import Error

from core import master_key
from core.master_key import MasterKeyError
from installation.services import is_migrated


def failing() -> tuple[str, ...]:
    """Qué parte falla. Un proveedor caído no cuenta: reiniciar KronLLM no lo arregla."""
    broken = []
    try:
        if not is_migrated():
            broken.append("migrations")
    except Error:
        broken.append("database")
    try:
        master_key.load(settings.KRONLLM)
    except MasterKeyError:
        broken.append("master_key")
    return tuple(broken)
