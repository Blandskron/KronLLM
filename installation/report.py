"""El resultado de ``kronllm doctor``. Sin Django: también cuenta por qué Django no arranca."""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum


class Status(StrEnum):
    OK = "ok"
    # Puede funcionar, pero alguien debe mirarlo.
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class Check:
    """Algo que se ha mirado. ``check``, ``status`` y ``code`` son estables: los lee un programa."""

    check: str
    status: Status
    code: str
    detail: str
    fix: str | None = None
    # Qué proveedor o alias, si es de uno.
    name: str | None = None


def broken_key(detail: str) -> Check:
    fix = "corrige lo que dice el mensaje o recupera el archivo de tu copia; no crees otra clave"
    return Check("master_key", Status.ERROR, "invalid", detail, fix)


LABELS = {Status.OK: "bien", Status.WARNING: "aviso", Status.ERROR: "falla"}


def passed(checks: Sequence[Check]) -> bool:
    return all(check.status != Status.ERROR for check in checks)


def as_json(checks: Sequence[Check]) -> str:
    """En ASCII: al redirigirlo, Windows no escribe UTF-8 y dejaría de ser JSON."""
    return json.dumps(
        {"ok": passed(checks), "checks": [asdict(check) for check in checks]}, indent=2
    )


def as_text(checks: Sequence[Check]) -> str:
    lines = []
    for check in checks:
        subject = f"{check.check} {check.name}" if check.name else check.check
        lines.append(f"{LABELS[check.status]:<5}  {subject}: {check.detail}")
        if check.fix:
            lines.append(f"       Arreglo: {check.fix}")
    return "\n".join(lines)
