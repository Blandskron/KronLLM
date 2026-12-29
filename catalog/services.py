"""Proveedores, credenciales y alias. Los usan la terminal y, después, la consola.

Todo cambio pasa por ``lock``: sin él, una rotación de la clave maestra podría dejar una credencial
cifrada con la clave que está retirando.
"""

import re
from collections.abc import Collection, Mapping
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet

from audit.services import record
from catalog.models import Alias, Credential, Provider
from core import master_key
from core.boundary import Boundary
from core.cipher import CannotOpen, Cipher, Place, Purpose
from core.net import NetworkError, destination
from core.secret import Secret
from providers.capabilities import read as read_capabilities
from providers.capabilities import written
from providers.profiles import PROFILES
from tenancy.models import Organization

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
MODEL = re.compile(r"[\x21-\x7e]{1,200}")
CREDENTIAL = re.compile(r"[\x21-\x7e]+")
MAX_CREDENTIAL = 8192
MAX_URL = 500


class CatalogError(Exception):
    """Su texto se puede enseñar. No repite lo escrito: pudo ser una clave fuera de su sitio."""


def lock() -> None:
    """Un cambio a la vez en toda la instancia, hasta que acabe la transacción.

    Lo que dependa de la clave maestra se lee **después**. SQLite ya serializa las escrituras.
    """
    Organization.objects.select_for_update(no_key=True).get(is_default=True)


# --- Alta


def read_credential(path: Path) -> Secret[str]:
    """De un archivo: como argumento o variable quedaría a la vista."""
    try:
        with path.open("rb") as file:
            data = file.read(MAX_CREDENTIAL + 1)
    except OSError, ValueError:
        # Sin la ruta: hay quien pega ahí la propia clave.
        raise CatalogError("no se puede leer el archivo de la credencial") from None
    try:
        text = data.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        # Lo que escribe «>» en Windows PowerShell 5.1 es UTF-16.
        raise CatalogError("el archivo de la credencial debe ser texto en UTF-8") from None
    if len(data) > MAX_CREDENTIAL or not CREDENTIAL.fullmatch(text):
        raise CatalogError("el archivo de la credencial debe contener solo la credencial")
    return Secret(text)


def _name(value: str) -> str:
    if not NAME.fullmatch(value):
        raise CatalogError(
            "un nombre lleva minúsculas sin acentos, cifras, punto, guion y guion bajo: 63 como "
            "mucho, y empieza por letra o cifra"
        )
    return value


def _base_url(value: str) -> str:
    """Una sola escritura por dirección, sin barra final."""
    try:
        address = destination(value, settings.KRONLLM.private_providers)
    except NetworkError as error:
        raise CatalogError(str(error)) from None
    if "?" in address.target or len(value) > MAX_URL:
        raise CatalogError(f"la dirección no lleva parámetros ni pasa de {MAX_URL} caracteres")
    return address.url.rstrip("/")


def save_provider(
    organization: Organization,
    name: str,
    kind: str,
    *,
    base_url: str | None = None,
    credential: Secret[str] | None = None,
    boundary: str = Boundary.EXTERNAL,
) -> Provider:
    """Lo crea o lo cambia. Sin ``credential``, y en la misma dirección, conserva la que tenga.

    ``boundary`` es si lo enviado sale de la red propia; sin decirlo, sale (ADR-10).
    """
    _name(name)
    if boundary not in set(Boundary):
        raise CatalogError("la frontera de un proveedor es «local» o «external»")
    if (profile := PROFILES.get(kind)) is None:
        raise CatalogError(f"el tipo de proveedor debe ser uno de: {', '.join(PROFILES)}")
    if (chosen := base_url or profile.base_url) is None:
        raise CatalogError(f"un proveedor «{kind}» necesita su dirección, que suele acabar en /v1")
    url = _base_url(chosen)
    with transaction.atomic():
        lock()
        found = Provider.objects.in_organization(organization).filter(name=name).first()
        before = None if found is None else (found.kind, found.base_url, found.boundary)
        provider = found or Provider(organization=organization, name=name)
        stored = _credentials(provider).exists()
        if credential is None and stored and provider.base_url != url:
            # Enviar la guardada a otro servidor sería regalársela.
            raise CatalogError("al cambiar la dirección hay que volver a dar la credencial")
        if credential is None and not stored and profile.needs_credential:
            raise CatalogError(f"un proveedor «{kind}» necesita credencial")
        provider.kind, provider.base_url, provider.boundary = kind, url, Boundary(boundary)
        provider.save()
        if before != (kind, url, boundary):
            action = "provider.create" if before is None else "provider.update"
            details = {"kind": kind, "base_url": url, "boundary": str(boundary)}
            record(action, name, organization_id=organization.pk, **details)
        if credential is not None and not _holds(provider, credential):
            sealed = cipher().seal(credential, place(provider))
            Credential.objects.in_organization(organization).update_or_create(
                provider=provider, defaults={"organization": organization, "sealed": sealed}
            )
            record("credential.set", name, organization_id=organization.pk)
    return provider


def save_alias(
    organization: Organization,
    name: str,
    *,
    provider: str,
    model: str,
    capabilities: Mapping[str, object] | None = None,
) -> Alias:
    """Lo crea o cambia adónde lleva. Las aplicaciones no se enteran.

    ``capabilities`` es lo que admite el modelo; sin darlas, se desconoce (ADR-08).
    """
    _name(name)
    if not MODEL.fullmatch(model):
        raise CatalogError("el modelo se escribe como lo llama su proveedor, sin espacios")
    try:
        declared = read_capabilities(capabilities or {})
    except ValueError as error:
        raise CatalogError(str(error)) from None
    with transaction.atomic():
        lock()
        target = find_provider(organization, provider)
        aliases = Alias.objects.in_organization(organization)
        before = aliases.filter(name=name).values_list("provider_id", "model", "capabilities")
        known = before.first()
        wanted = {"provider": target, "model": model, "capabilities": declared}
        alias, _ = aliases.update_or_create(
            name=name,
            defaults=wanted,
            create_defaults={"organization": organization, **wanted},
        )
        if known != (target.pk, model, declared):
            action = "alias.create" if known is None else "alias.update"
            details: dict[str, str | list[str]] = {"provider": provider, "model": model}
            if declared or (known and known[2]):
                details["capabilities"] = written(declared)
            record(action, name, organization_id=organization.pk, **details)
    return alias


def check_aliases(organization: Organization, names: Collection[str]) -> None:
    """Antes de limitar una clave a unos alias: uno mal escrito la dejaría sin poder usarse."""
    aliases = Alias.objects.in_organization(organization)
    known = set(aliases.values_list("name", flat=True))
    if not set(names) <= known:
        exist = ", ".join(sorted(known)) or "ninguno todavía"
        raise CatalogError(f"hay un alias que no existe. Existen: {exist}")


def find_provider(organization: Organization, name: str) -> Provider:
    found = Provider.objects.in_organization(organization).filter(name=name).first()
    if found is None:
        raise CatalogError("no hay ningún proveedor con ese nombre")
    return found


# --- Credenciales


def _credentials(provider: Provider) -> QuerySet[Credential]:
    organization = provider.organization
    return Credential.objects.in_organization(organization).filter(provider_id=provider.pk)


def _holds(provider: Provider, credential: Secret[str]) -> bool:
    """Si ya la guarda para esa dirección. Cifrarla otra vez cambiaría la fila sin cambiar nada."""
    if (row := _credentials(provider).first()) is None:
        return False
    try:
        return cipher().open(row.sealed, place(provider)).reveal() == credential.reveal()
    except CannotOpen:
        return False


def cipher() -> Cipher:
    return Cipher(master_key.load(settings.KRONLLM), Purpose.PROVIDER_CREDENTIAL)


def place(provider: Provider) -> Place:
    """Atada también a la dirección: quien altere la base no puede enviarla a otro servidor."""
    organization = str(provider.organization_id)
    return Place("catalog.credential", str(provider.pk), provider.base_url, organization)


def open_credential(provider: Provider) -> Secret[str] | None:
    """Solo para llamar al proveedor. Ninguna pantalla ni orden la enseña."""
    with transaction.atomic():
        lock()
        if (row := _credentials(provider).first()) is None:
            return None
        try:
            return cipher().open(row.sealed, place(provider))
        except CannotOpen as error:
            raise _unreadable(provider, error) from None


def _unreadable(provider: Provider, error: CannotOpen) -> CatalogError:
    return CatalogError(f"credencial de «{provider.name}»: {error}. Se arregla volviendo a darla")


def has_credentials() -> bool:
    return Credential.objects.across_organizations().exists()


def unreadable_credentials() -> list[str]:
    """Los proveedores cuya credencial no abre la clave maestra. Solo mira: no cambia nada."""
    opener, names = cipher(), []
    for row in Credential.objects.across_organizations().select_related("provider"):
        try:
            opener.open(row.sealed, place(row.provider))
        except CannotOpen:
            names.append(row.provider.name)
    return sorted(names)


def renew_credentials() -> int:
    """Pasa todas a la clave maestra actual, dentro de ``lock``. Devuelve cuántas cambió."""
    current, renewed = cipher(), 0
    for row in Credential.objects.across_organizations().select_related("provider"):
        try:
            sealed = current.renew(row.sealed, place(row.provider))
        except CannotOpen as error:
            raise _unreadable(row.provider, error) from None
        if sealed is not None:
            Credential.objects.across_organizations().filter(pk=row.pk).update(sealed=sealed)
            renewed += 1
    return renewed
