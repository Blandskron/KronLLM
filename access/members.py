"""Roles en una organización y la decisión de permiso con la base (T4-01)."""

from dataclasses import dataclass

from django.db import transaction

from access.models import Membership, User, normal_email
from access.permissions import Permission, Role, allows, held, may_grant, may_remove
from access.services import AccessError
from audit.services import record
from tenancy.models import Organization


@dataclass(frozen=True)
class Terminal:
    """Quien ejecuta órdenes en el servidor: controla la instancia, así que puede todo."""


TERMINAL = Terminal()
type Who = User | Terminal


class Denied(AccessError):
    def __init__(self) -> None:
        super().__init__("no tienes permiso para eso")


class NoSuchUser(AccessError):
    def __init__(self) -> None:
        super().__init__("no hay ninguna cuenta activa con ese correo")


class NotAMember(AccessError):
    def __init__(self) -> None:
        super().__init__("esa cuenta no tiene ningún rol en esta organización")


def _role(user: User, organization: Organization) -> str | None:
    found = Membership.objects.in_organization(organization).filter(user=user).first()
    return found.role if found else None


def permissions(who: Who, organization: Organization | None) -> frozenset[Permission]:
    """Lo que ``who`` puede en ``organization``; sin ella, solo lo de la instancia."""
    if isinstance(who, Terminal):
        return held(owner=True, active=True, role=None)
    if not isinstance(who, User) or who._state.adding:
        return frozenset()
    role = _role(who, organization) if organization is not None else None
    return held(owner=who.is_owner, active=who.is_active, role=role)


def allowed(who: Who, permission: object, organization: Organization | None = None) -> bool:
    """La decisión. Todo el plano de control pregunta aquí; deniega lo que no reconoce."""
    if permission != Permission.PLATFORM and organization is None:
        return False
    return allows(permissions(who, organization), permission)


def require(who: Who, permission: Permission, organization: Organization | None = None) -> None:
    if not allowed(who, permission, organization):
        raise Denied


def members(who: Who, organization: Organization) -> list[tuple[str, str]]:
    """Correo y rol, por correo. Los propietarios de la instancia no aparecen: no son roles."""
    require(who, Permission.READ, organization)
    rows = Membership.objects.in_organization(organization).select_related("user")
    return sorted((row.user.email, row.role) for row in rows)


def _user(email: str) -> User:
    found = User.objects.filter(email=normal_email(email), is_active=True).first()
    if found is None:
        raise NoSuchUser
    return found


def _by(who: Who) -> str:
    return "terminal" if isinstance(who, Terminal) else str(who.pk)


def grant(who: Who, organization: Organization, email: str, role: str) -> Membership:
    """Da o cambia el rol de una cuenta. Nadie concede lo que no tiene."""
    try:
        wanted = Role(role)
    except ValueError:
        raise AccessError(f"rol desconocido; son {', '.join(Role)}") from None
    mine = permissions(who, organization)
    user = _user(email)
    with transaction.atomic():
        current = Membership.objects.in_organization(organization).filter(user=user)
        found = current.select_for_update().first()
        if not may_grant(mine, wanted, found.role if found else None):
            raise Denied
        if found is None:
            found = Membership.objects.create(organization=organization, user=user, role=wanted)
        else:
            found.role = wanted
            found.save(update_fields=["role"])
        record(
            "member.grant",
            str(user.pk),
            organization_id=organization.pk,
            role=str(wanted),
            by=_by(who),
        )
    return found


def revoke(who: Who, organization: Organization, email: str) -> None:
    mine = permissions(who, organization)
    user = _user(email)
    with transaction.atomic():
        found = Membership.objects.in_organization(organization).filter(user=user)
        row = found.select_for_update().first()
        if row is None:
            if not may_remove(mine, None):
                raise Denied
            raise NotAMember
        if not may_remove(mine, row.role):
            raise Denied
        row.delete()
        record("member.revoke", str(user.pk), organization_id=organization.pk, by=_by(who))
