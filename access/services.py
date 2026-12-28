"""Cuentas locales y sesión de la consola. La API de aplicaciones no usa nada de esto."""

from dataclasses import dataclass, field
from datetime import timedelta
from ipaddress import IPv6Address, IPv6Network, ip_address

from django.contrib import auth
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.models import Session
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from access.limits import Limit, reset, spend
from access.models import User, normal_email
from audit.services import record

# Por cuenta, aunque cambie de dirección; y por dirección, aunque cambie de cuenta.
ACCOUNT = Limit("login.account", 10, timedelta(minutes=15))
ADDRESS = Limit("login.address", 50, timedelta(minutes=15))


class AccessError(Exception):
    """Su texto se puede enseñar a quien lo provoca."""


class InvalidCredentials(AccessError):
    """La misma respuesta si la cuenta no existe, está desactivada o la contraseña es otra."""

    def __init__(self) -> None:
        super().__init__("el correo o la contraseña no son correctos")


class NotAnOwner(AccessError):
    def __init__(self) -> None:
        super().__init__("no hay ningún propietario con ese correo")


@dataclass(frozen=True)
class NewUser:
    email: str
    password: str = field(repr=False)
    name: str = ""

    def validate(self) -> None:
        """Lanza ``ValidationError``. Es caro llegar a la base para saber que falta la arroba."""
        user = User(email=normal_email(self.email), name=self.name)
        # Sin mirar si ya existe: lo sabría cualquiera, antes de demostrar que puede preguntar.
        user.clean_fields(exclude=["password"])
        validate_password(self.password, user)


def create_owner(new: NewUser) -> User:
    """Solo desde la instalación, que garantiza que ocurre una vez. No comprueba nada más."""
    return User.objects.create_user(new.email, new.password, name=new.name, is_owner=True)


def _network(address: str) -> str:
    """En IPv6 cada cliente dispone de una red /64 entera: contar direcciones no limita nada."""
    try:
        found = ip_address(address)
    except ValueError:
        return "desconocida"
    if isinstance(found, IPv6Address):
        if found.ipv4_mapped is None:
            return str(IPv6Network((int(found), 64), strict=False))
        found = found.ipv4_mapped
    return str(found)


def log_in(request: HttpRequest, email: str, password: str) -> User:
    """Abre una sesión nueva, o lanza ``InvalidCredentials`` o ``TooManyAttempts``."""
    account = normal_email(email)
    spend(ADDRESS, _network(request.META.get("REMOTE_ADDR", "")))
    spend(ACCOUNT, account)
    user = auth.authenticate(request, username=account, password=password)
    if not isinstance(user, User):
        raise InvalidCredentials
    reset(ACCOUNT, account)
    Session.objects.filter(expire_date__lte=timezone.now()).delete()
    # Django cambia el identificador: uno puesto por otro antes de entrar no sirve después.
    auth.login(request, user)
    return user


def log_out(request: HttpRequest) -> None:
    auth.logout(request)


def recover_owner(email: str, password: str) -> User:
    """Desde la terminal. La contraseña nueva cierra sus sesiones: cada una lleva su huella."""
    user = User.objects.filter(email=normal_email(email), is_owner=True).first()
    if user is None:
        raise NotAnOwner
    validate_password(password, user)
    user.set_password(password)
    user.is_active = True
    with transaction.atomic():
        user.save(update_fields=["password", "is_active"])
        record("owner.recover", str(user.pk))
    reset(ACCOUNT, user.email)
    return user


def owner_emails() -> list[str]:
    owners = User.objects.filter(is_owner=True).order_by("created_at")
    return list(owners.values_list("email", flat=True))
