"""Quién puede hacer qué (T4-01). Puro: decide con lo que se le da y no consulta nada.

Una sola decisión para todo el plano de control, que deniega por defecto: lo que no está en la
tabla de un rol no se concede, y un permiso desconocido tampoco.
"""

from collections.abc import Mapping
from enum import StrEnum


class Permission(StrEnum):
    # De la instancia: organizaciones, cuentas e instalación. Solo el propietario.
    PLATFORM = "platform.manage"
    READ = "organization.read"
    MEMBERS = "organization.members"
    PROVIDERS = "organization.providers"
    ALIASES = "organization.aliases"
    KEYS = "organization.keys"
    USAGE = "organization.usage"
    AUDIT = "organization.audit"


class Role(StrEnum):
    """Lo que una persona es en una organización. Ninguno llega a la instancia."""

    ADMIN = "admin"
    DEVELOPER = "developer"
    VIEWER = "viewer"


ORGANIZATION = frozenset(permission for permission in Permission if permission != "platform.manage")
GRANTS: Mapping[Role, frozenset[Permission]] = {
    Role.ADMIN: ORGANIZATION,
    Role.DEVELOPER: frozenset(
        {Permission.READ, Permission.ALIASES, Permission.KEYS, Permission.USAGE}
    ),
    Role.VIEWER: frozenset({Permission.READ, Permission.USAGE}),
}
EVERYTHING = frozenset(Permission)


def held(*, owner: bool, active: bool, role: str | None) -> frozenset[Permission]:
    """Lo que tiene una persona en una organización. Una cuenta desactivada, nada."""
    if not active:
        return frozenset()
    if owner:
        return EVERYTHING
    if role is None or role not in GRANTS:
        return frozenset()
    return GRANTS[Role(role)]


def allows(mine: frozenset[Permission], permission: object) -> bool:
    return isinstance(permission, Permission) and permission in mine


def may_grant(mine: frozenset[Permission], role: object, current: str | None) -> bool:
    """Nadie concede lo que no tiene, ni cambia a quien tiene algo que él no tiene."""
    if Permission.MEMBERS not in mine or not isinstance(role, Role):
        return False
    return GRANTS[role] <= mine and may_remove(mine, current)


def may_remove(mine: frozenset[Permission], current: str | None) -> bool:
    if Permission.MEMBERS not in mine:
        return False
    if current is None:
        return True
    return current in GRANTS and GRANTS[Role(current)] <= mine
