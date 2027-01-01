"""``kronllm.toml``: los proveedores y alias que debe haber, para instalar sin pantalla (ADR-24).

El archivo puede ir al repositorio: dice en qué archivo está cada credencial y nunca la contiene.
Los errores dicen dónde está el fallo sin repetir lo escrito: pudo ser una clave fuera de su sitio.
"""

import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from enum import StrEnum
from pathlib import Path
from typing import Any

from django.db import transaction

from catalog.models import Alias, Provider
from catalog.prices import FIELDS, Price, nanos, save_price
from catalog.services import (
    NAME,
    CatalogError,
    lock,
    read_credential,
    save_alias,
    save_provider,
)
from core.boundary import Boundary
from providers.capabilities import FEATURES, LIMITS
from tenancy.models import Organization

FILE = "kronllm.toml"
PROVIDER = "proveedor"
ALIAS = "alias"
PRICE = "precio"
PRICE_FIELDS = {"provider", "model", "currency", "source", "since", *FIELDS}


@dataclass(frozen=True)
class Entry:
    name: str
    # Cómo nombrarla en un error.
    where: str
    fields: Mapping[str, str]
    # Lo que no es texto: en un alias, sus capacidades, ``destinations`` y ``allow_external``.
    typed: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Declaration:
    providers: tuple[Entry, ...]
    aliases: tuple[Entry, ...]
    # Desde ella se busca una credencial con ruta relativa.
    folder: Path
    prices: tuple[Price, ...] = ()


class Change(StrEnum):
    CREATED = "creado"
    UPDATED = "cambiado"
    SAME = "sin cambios"
    # Todavía no se borra nada: se dice, porque un alias que ya no se nombra sigue respondiendo.
    UNDECLARED = "sigue igual, aunque el archivo no lo nombra"


@dataclass(frozen=True)
class Applied:
    kind: str
    name: str
    change: Change


# --- Leer


def read(path: Path) -> Declaration:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError:
        raise CatalogError(
            f"no se puede leer el archivo: se busca {FILE} en la carpeta actual, o el de --file"
        ) from None
    except UnicodeDecodeError:
        # Lo que escribe «>» en Windows PowerShell 5.1 es UTF-16.
        raise CatalogError("el archivo debe ser texto en UTF-8") from None
    try:
        found = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise CatalogError(
            f"línea {error.lineno}, columna {error.colno}: no es TOML válido. Los textos van entre "
            "comillas, y las rutas, con /"
        ) from None
    if not found or not found.keys() <= {"providers", "aliases", "prices"}:
        raise CatalogError(
            "el archivo lleva apartados [providers.nombre], [aliases.nombre] y [[prices]]"
        )
    return Declaration(
        _entries(
            found, "providers", PROVIDER, {"kind"}, {"base_url", "credential_file", "boundary"}
        ),
        _aliases(found),
        path.absolute().parent,
        _prices(found),
    )


def _prices(found: Mapping[str, Any]) -> tuple[Price, ...]:
    """T4-04: ``[[prices]]``, uno por modelo y fecha. Los importes, por millón de tokens."""
    table = found.get("prices", [])
    if not isinstance(table, list) or not all(isinstance(row, dict) for row in table):
        raise CatalogError("cada precio va en su propio apartado [[prices]]")
    prices = []
    for number, row in enumerate(table, start=1):
        where = f"precio número {number}"
        if not row.keys() <= PRICE_FIELDS:
            raise CatalogError(f"{where}: solo admite {', '.join(sorted(PRICE_FIELDS))}")
        if missing := sorted(
            {"provider", "model", "currency", "input", "output", "source", "since"} - row.keys()
        ):
            raise CatalogError(f"{where}: falta {', '.join(missing)}")
        for name in ("provider", "model", "currency", "source"):
            if not isinstance(row[name], str):
                raise CatalogError(f"{where}: {name} es un texto entre comillas")
        try:
            amounts = {name: nanos(row[name], name) if name in row else None for name in FIELDS}
            prices.append(
                Price(
                    row["provider"],
                    row["model"],
                    row["currency"],
                    source=row["source"],
                    since=_since(row["since"]),
                    **amounts,  # type: ignore[arg-type]
                )
            )
        except CatalogError as error:
            raise CatalogError(f"{where}: {error}") from None
    return tuple(prices)


def _since(value: object) -> datetime:
    """Una fecha es desde su comienzo, en UTC; una fecha y hora, con su zona."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise CatalogError("since con hora necesita zona, como 2026-12-01T00:00:00Z")
        return value
    if isinstance(value, date):
        return datetime.combine(value, time(), UTC)
    raise CatalogError("since es una fecha sin comillas, como 2026-12-01")


def _aliases(found: Mapping[str, Any]) -> tuple[Entry, ...]:
    """Con un destino, ``provider`` y ``model``; con varios, ``destinations`` (T3-01)."""
    typed = {*FEATURES, *LIMITS, "destinations", "allow_external", "retry_uncertain"}
    typed |= {"per_minute", "at_once"}
    entries = _entries(found, "aliases", ALIAS, set(), {"provider", "model"}, typed)
    for entry in entries:
        if "destinations" in entry.typed:
            continue
        if missing := sorted({"provider", "model"} - entry.fields.keys()):
            raise CatalogError(f"{entry.where}: falta {', '.join(missing)}, o destinations")
    return entries


def _entries(
    found: Mapping[str, Any],
    section: str,
    kind: str,
    needed: set[str],
    optional: set[str],
    typed: frozenset[str] | set[str] = frozenset(),
) -> tuple[Entry, ...]:
    entries = []
    table = found.get(section, {})
    if not isinstance(table, dict):
        raise CatalogError(f"cada {kind} va en su propio apartado, como [{section}.nombre]")
    for number, (name, fields) in enumerate(table.items(), start=1):
        where = f"{kind} «{name}»" if NAME.fullmatch(name) else f"{kind} número {number}"
        if not isinstance(fields, dict):
            raise CatalogError(f"cada {kind} va en su propio apartado, como [{section}.nombre]")
        if any(isinstance(value, dict) for value in fields.values()):
            raise CatalogError(
                f'{where}: un nombre con punto va entre comillas, como [{section}."a.b"]'
            )
        if not fields.keys() <= needed | optional | typed:
            known = ", ".join(sorted(needed | optional | typed))
            hint = ". La credencial no se escribe aquí" if "credential_file" in optional else ""
            raise CatalogError(f"{where}: solo admite {known}{hint}")
        if missing := sorted(needed - fields.keys()):
            raise CatalogError(f"{where}: falta {', '.join(missing)}")
        texts = {name: value for name, value in fields.items() if name not in typed}
        for name_, value in texts.items():
            if not isinstance(value, str) or not value:
                raise CatalogError(f"{where}: {name_} debe ser un texto entre comillas, no vacío")
        others = {name_: value for name_, value in fields.items() if name_ in typed}
        entries.append(Entry(name, where, texts, others))
    return tuple(entries)


# --- Aplicar


def apply(organization: Organization, declaration: Declaration) -> list[Applied]:
    """Todo o nada. Repetirlo no cambia nada, y lo que el archivo no nombra se queda como está."""
    credentials = {}
    for entry in declaration.providers:
        if (file := entry.fields.get("credential_file")) is not None:
            with _naming(entry):
                credentials[entry.name] = read_credential(declaration.folder / file)
    with transaction.atomic():
        lock()
        before = _stored(organization)
        for entry in declaration.providers:
            kind, base_url = entry.fields["kind"], entry.fields.get("base_url")
            credential = credentials.get(entry.name)
            boundary = entry.fields.get("boundary", Boundary.EXTERNAL)
            with _naming(entry):
                save_provider(
                    organization,
                    entry.name,
                    kind,
                    base_url=base_url,
                    credential=credential,
                    boundary=boundary,
                )
        for entry in declaration.aliases:
            with _naming(entry):
                _save_alias(organization, entry)
        priced = []
        for number, price in enumerate(declaration.prices, start=1):
            try:
                _, created = save_price(organization, price)
            except CatalogError as error:
                raise CatalogError(f"precio número {number}: {error}") from None
            changed = Change.CREATED if created else Change.SAME
            priced.append(Applied(PRICE, f"{price.provider} {price.model}", changed))
        after = _stored(organization)
    declared = {(PROVIDER, entry.name) for entry in declaration.providers}
    declared |= {(ALIAS, entry.name) for entry in declaration.aliases}

    def change(key: tuple[str, str]) -> Change:
        if key not in declared:
            return Change.UNDECLARED
        if key not in before:
            return Change.CREATED
        return Change.SAME if before[key] == after[key] else Change.UPDATED

    return [*(Applied(*key, change(key)) for key in after), *priced]


def _save_alias(organization: Organization, entry: Entry) -> None:
    typed = dict(entry.typed)
    destinations = typed.pop("destinations", None)
    allow_external = typed.pop("allow_external", False)
    retry_uncertain = typed.pop("retry_uncertain", False)
    for name, value in (("allow_external", allow_external), ("retry_uncertain", retry_uncertain)):
        if not isinstance(value, bool):
            raise CatalogError(f"{name} es true o false")
    if destinations is not None and not isinstance(destinations, list):
        raise CatalogError(
            "destinations es una lista de destinos, como [{ provider = …, model = … }]"
        )
    if destinations is None:
        # Con un destino, lo que no es texto (capacidades, ritmo) es de ese destino.
        destinations = [{**entry.fields, **typed}]
    elif typed:
        known = ", ".join(sorted(typed))
        raise CatalogError(f"con destinations, {known} va dentro de cada destino")
    save_alias(
        organization,
        entry.name,
        destinations=destinations,
        allow_external=allow_external is True,
        retry_uncertain=retry_uncertain is True,
    )


@contextmanager
def _naming(entry: Entry) -> Iterator[None]:
    """Los servicios no saben de qué apartado del archivo viene lo que rechazan."""
    try:
        yield
    except CatalogError as error:
        raise CatalogError(f"{entry.where}: {error}") from None


def _stored(organization: Organization) -> dict[tuple[str, str], object]:
    """Lo que hay en la base, para decir qué cambió de verdad y no qué se pidió."""
    providers = Provider.objects.in_organization(organization).order_by("name")
    aliases = Alias.objects.in_organization(organization).order_by("name")
    return {
        (PROVIDER, name): rest
        for name, *rest in providers.values_list("name", "kind", "base_url", "credential__sealed")
    } | {(ALIAS, name): rest for name, *rest in aliases.values_list("name", "revision")}
