"""Proveedores, credenciales y alias. Los usan la terminal y, después, la consola.

Todo cambio pasa por ``lock``: sin él, una rotación de la clave maestra podría dejar una credencial
cifrada con la clave que está retirando.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.db import models, transaction
from django.db.models import QuerySet

from audit.services import record
from catalog.models import Alias, Credential, Destination, Provider, Revision
from core import master_key
from core.boundary import Boundary
from core.cipher import CannotOpen, Cipher, Place, Purpose
from core.net import NetworkError, destination
from core.secret import Secret
from providers.capabilities import FEATURES, LIMITS, written
from providers.capabilities import read as read_capabilities
from providers.profiles import PROFILES
from tenancy.models import Organization

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
MODEL = re.compile(r"[\x21-\x7e]{1,200}")
CREDENTIAL = re.compile(r"[\x21-\x7e]+")
MAX_CREDENTIAL = 8192
MAX_URL = 500


class CatalogError(Exception):
    """Su texto se puede enseñar. No repite lo escrito: pudo ser una clave fuera de su sitio."""


# Los tipos de proveedor que se pueden dar de alta, para quien los ofrece a elegir.
KINDS: tuple[str, ...] = tuple(PROFILES)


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


# Más que esto no ordena mejor: es más fácil equivocarse.
MOST_PRIORITY = 100
MOST_WEIGHT = 1000
DESTINATION_FIELDS = {
    *("provider", "model", "priority", "weight", "capabilities", "per_minute", "at_once")
}
# Más que esto es lo mismo que no limitar.
MOST_PACE = 100_000
type Key = tuple[object, ...]


@dataclass(frozen=True)
class Wanted:
    """Un destino como lo pide quien administra, antes de buscar su proveedor."""

    provider: str
    model: str
    priority: int = 1
    weight: int = 1
    capabilities: Mapping[str, bool | int] = field(default_factory=dict)
    per_minute: int | None = None
    at_once: int | None = None

    def key(self) -> Key:
        return (
            *(self.provider, self.model, self.priority, self.weight),
            *(_sorted(self.capabilities), self.per_minute or 0, self.at_once or 0),
        )


def _sorted(capabilities: Mapping[str, bool | int]) -> str:
    return ",".join(written(capabilities))


def save_alias(
    organization: Organization,
    name: str,
    *,
    provider: str | None = None,
    model: str | None = None,
    capabilities: Mapping[str, object] | None = None,
    destinations: Sequence[object] | None = None,
    allow_external: bool = False,
    retry_uncertain: bool = False,
) -> Alias:
    """Lo crea o publica otra revisión, si cambia adónde lleva. Las aplicaciones no se enteran.

    Con un destino, ``provider``, ``model`` y ``capabilities``; con varios, ``destinations``
    (T3-01). ``capabilities`` es lo que admite el modelo; sin darlas, se desconoce (ADR-08).
    ``allow_external`` deja mezclar destinos locales y externos (ADR-10), y ``retry_uncertain``,
    probar otro destino tras un fallo que pudo cobrarse (ADR-09).
    """
    _name(name)
    wanted = _wanted(provider, model, capabilities, destinations)
    with transaction.atomic():
        lock()
        found = {item.provider: find_provider(organization, item.provider) for item in wanted}
        boundaries = {found[item.provider].boundary for item in wanted}
        if len(boundaries) > 1 and not allow_external:
            raise CatalogError(
                "mezcla proveedores locales y externos: si puede salir de tu red, declara "
                "allow_external = true"
            )
        aliases = Alias.objects.in_organization(organization)
        alias = aliases.filter(name=name).first()
        before = _published(organization, alias) if alias else None
        if before == (sorted(item.key() for item in wanted), allow_external, retry_uncertain):
            return alias  # type: ignore[return-value]
        if alias is None:
            alias = aliases.create(organization=organization, name=name, revision=1)
            number = 1
        else:
            known = Revision.objects.in_organization(organization).filter(alias=alias)
            number = (known.aggregate(models.Max("number"))["number__max"] or 0) + 1
        revision = Revision.objects.create(
            organization=organization,
            alias=alias,
            number=number,
            allow_external=allow_external,
            retry_uncertain=retry_uncertain,
        )
        Destination.objects.in_organization(organization).bulk_create(
            Destination(
                organization=organization,
                revision=revision,
                provider=found[item.provider],
                model=item.model,
                priority=item.priority,
                weight=item.weight,
                capabilities=dict(item.capabilities),
                per_minute=item.per_minute,
                at_once=item.at_once,
            )
            for item in wanted
        )
        alias.revision = number
        alias.save(update_fields=["revision"])
        action = "alias.create" if before is None else "alias.update"
        details = _said(wanted, before)
        if retry_uncertain:
            details["retry_uncertain"] = "true"
        record(action, name, organization_id=organization.pk, **details, revision=number)
    return alias


def _wanted(
    provider: str | None,
    model: str | None,
    capabilities: Mapping[str, object] | None,
    destinations: Sequence[object] | None,
) -> list[Wanted]:
    if destinations is None:
        if provider is None or model is None:
            raise CatalogError("un alias lleva provider y model, o destinations")
        destinations = [{"provider": provider, "model": model, "capabilities": capabilities or {}}]
    elif provider is not None or model is not None or capabilities:
        raise CatalogError(
            "con destinations, provider, model y las capacidades van dentro de cada destino"
        )
    if not destinations:
        raise CatalogError("destinations necesita al menos un destino")
    wanted = []
    for number, entry in enumerate(destinations, start=1):
        where = f"destino {number}: " if len(destinations) > 1 else ""
        if not isinstance(entry, Mapping):
            raise CatalogError(f"{where}cada destino es una tabla con provider y model")
        if unknown := sorted(set(entry) - DESTINATION_FIELDS - {*FEATURES, *LIMITS}):
            raise CatalogError(f"{where}no admite {', '.join(unknown)}")
        named, served = entry.get("provider"), entry.get("model")
        if not isinstance(named, str) or not isinstance(served, str):
            raise CatalogError(f"{where}provider y model son textos entre comillas")
        if not MODEL.fullmatch(served):
            raise CatalogError(
                f"{where}el modelo se escribe como lo llama su proveedor, sin espacios"
            )
        priority = _count(entry.get("priority", 1), "priority", MOST_PRIORITY, where)
        weight = _count(entry.get("weight", 1), "weight", MOST_WEIGHT, where)
        paces = [entry.get(name) for name in ("per_minute", "at_once")]
        per_minute, at_once = (
            None if value is None else _count(value, name, MOST_PACE, where)
            for value, name in zip(paces, ("per_minute", "at_once"), strict=True)
        )
        declared = {k: v for k, v in entry.items() if k in FEATURES or k in LIMITS}
        inner = entry.get("capabilities") or {}
        if not isinstance(inner, Mapping):
            raise CatalogError(f"{where}capabilities es una tabla")
        try:
            known = read_capabilities({**inner, **declared})
        except ValueError as error:
            raise CatalogError(f"{where}{error}") from None
        wanted.append(Wanted(named, served, priority, weight, known, per_minute, at_once))
    if len({(item.provider, item.model) for item in wanted}) < len(wanted):
        raise CatalogError("hay un destino repetido: mismo proveedor y modelo")
    return wanted


def _count(value: object, name: str, most: int, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
        raise CatalogError(f"{where}{name} es un número entero entre 1 y {most}")
    return value


def _published(organization: Organization, alias: Alias) -> tuple[list[Key], bool, bool] | None:
    """Lo que dice la revisión en uso, para comparar con lo pedido."""
    revisions = Revision.objects.in_organization(organization)
    revision = revisions.filter(alias=alias, number=alias.revision).first()
    if revision is None:
        return None
    destinations = Destination.objects.in_organization(organization)
    rows = destinations.filter(revision=revision).select_related("provider")
    keys = sorted(
        Wanted(
            row.provider.name,
            row.model,
            row.priority,
            row.weight,
            row.capabilities,
            row.per_minute,
            row.at_once,
        ).key()
        for row in rows
    )
    return keys, revision.allow_external, revision.retry_uncertain


def _said(
    wanted: list[Wanted], before: tuple[list[Key], bool, bool] | None
) -> dict[str, str | list[str]]:
    """Para el registro: el destino, si es uno; si son varios, cada uno en una línea."""
    plain = all(item.per_minute is None and item.at_once is None for item in wanted)
    if len(wanted) == 1 and wanted[0].priority == wanted[0].weight == 1 and plain:
        (only,) = wanted
        details: dict[str, str | list[str]] = {"provider": only.provider, "model": only.model}
        if only.capabilities or (before and any(key[4] for key in before[0])):
            details["capabilities"] = written(only.capabilities)
        return details
    lines = [
        f"{item.provider}/{item.model} priority={item.priority} weight={item.weight}"
        + (f" {_sorted(item.capabilities)}" if item.capabilities else "")
        + (f" per_minute={item.per_minute}" if item.per_minute else "")
        + (f" at_once={item.at_once}" if item.at_once else "")
        for item in wanted
    ]
    return {"destinations": lines}


def published(alias: Alias) -> list[Destination]:
    """Los destinos de la revisión en uso, el preferido primero."""
    rows = Destination.objects.in_organization(alias.organization).filter(
        revision__alias=alias, revision__number=alias.revision
    )
    return list(rows.select_related("provider").order_by("priority", "provider__name", "model"))


def use_revision(organization: Organization, name: str, number: int) -> Alias:
    """Volver atrás, o adelante: el alias pasa a usar esa revisión, que ya existía."""
    with transaction.atomic():
        lock()
        alias = Alias.objects.in_organization(organization).filter(name=name).first()
        if alias is None:
            raise CatalogError("no hay ningún alias con ese nombre")
        revisions = Revision.objects.in_organization(organization).filter(alias=alias)
        revision = revisions.filter(number=number).first()
        if revision is None:
            known = ", ".join(
                str(n) for n in revisions.order_by("number").values_list("number", flat=True)
            )
            raise CatalogError(f"ese alias no tiene esa revisión. Tiene: {known}")
        destinations = Destination.objects.in_organization(organization).filter(revision=revision)
        boundaries = set(destinations.values_list("provider__boundary", flat=True))
        if len(boundaries) > 1 and not revision.allow_external:
            raise CatalogError("esa revisión mezcla ahora proveedores locales y externos")
        if alias.revision != number:
            alias.revision = number
            alias.save(update_fields=["revision"])
            record("alias.use", name, organization_id=organization.pk, revision=number)
    return alias


def revisions(organization: Organization, name: str) -> list[tuple[int, bool, list[str]]]:
    """Las de un alias, de la más nueva a la más vieja: número, si es la de ahora y sus destinos."""
    alias = Alias.objects.in_organization(organization).filter(name=name).first()
    if alias is None:
        raise CatalogError("no hay ningún alias con ese nombre")
    rows = (
        Destination.objects.in_organization(organization)
        .filter(revision__alias=alias)
        .select_related("provider", "revision")
        .order_by("-revision__number", "priority", "provider__name", "model")
    )
    found: dict[int, list[str]] = {}
    for row in rows:
        line = f"{row.provider.name}/{row.model} priority={row.priority} weight={row.weight}"
        found.setdefault(row.revision.number, []).append(line)
    return [(number, number == alias.revision, lines) for number, lines in found.items()]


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
