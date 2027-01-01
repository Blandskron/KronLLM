"""Precios con versión (T4-04): de dónde salen y desde cuándo valen. Lo desconocido no es cero.

Un precio se da por millón de tokens, en la moneda del proveedor, como texto decimal: «0.59».
Se guarda en milmillonésimas, entero, para que sumar sea exacto en los dos motores.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from audit.services import record
from catalog.models import PriceVersion
from catalog.services import MODEL, NAME, CatalogError
from tenancy.models import Organization

NANO = 10**9
MAX_PRICE = Decimal(10_000)
CURRENCY = re.compile(r"[A-Z]{3}")
FIELDS = ("input", "output", "cache_read", "cache_write")


def nanos(value: object, name: str) -> int:
    """De «0.59» a 590 000 000. Con texto: un número de coma flotante ya no es exacto."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise CatalogError(f'{name} es un precio entre comillas, como "0.59"')
    try:
        found = Decimal(value.strip() if isinstance(value, str) else value)
    except InvalidOperation:
        raise CatalogError(f'{name} es un precio entre comillas, como "0.59"') from None
    if not found.is_finite() or not 0 <= found <= MAX_PRICE:
        raise CatalogError(f"{name} va de 0 a {MAX_PRICE} por millón de tokens")
    scaled = found * NANO
    if scaled != scaled.to_integral_value():
        raise CatalogError(f"{name} admite hasta 9 decimales")
    return int(scaled)


def shown(value: int | None) -> str:
    """De milmillonésimas a texto, sin ceros de sobra."""
    if value is None:
        return "?"
    text = f"{Decimal(value) / NANO:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Price:
    provider: str
    model: str
    currency: str
    input: int
    output: int
    cache_read: int | None
    cache_write: int | None
    source: str
    since: datetime


def _checked(price: Price) -> None:
    if not NAME.fullmatch(price.provider):
        raise CatalogError("provider es el nombre de un proveedor, en minúsculas")
    if not MODEL.fullmatch(price.model):
        raise CatalogError("model es el modelo como lo llama el proveedor, sin espacios")
    if not CURRENCY.fullmatch(price.currency):
        raise CatalogError('currency es el código de tres letras de la moneda, como "USD"')
    if not price.source.strip() or len(price.source) > 500:
        raise CatalogError("source dice de dónde sale el precio: su página o el contrato")
    if timezone.is_naive(price.since):
        raise CatalogError("since necesita zona horaria")


def save_price(organization: Organization, price: Price) -> tuple[PriceVersion, bool]:
    """Añade una versión, salvo que la vigente en esa fecha ya diga lo mismo. Nunca cambia otra."""
    _checked(price)
    values = {name: getattr(price, name) for name in ("currency", *FIELDS, "source")}
    with transaction.atomic():
        same = PriceVersion.objects.in_organization(organization).filter(
            provider=price.provider, model=price.model, since=price.since
        )
        if found := same.first():
            if all(getattr(found, name) == value for name, value in values.items()):
                return found, False
            raise CatalogError(
                "ya hay un precio con esa fecha y otros importes: los precios no se cambian, se "
                "añade otro con una fecha nueva"
            )
        created = PriceVersion.objects.create(
            organization=organization,
            provider=price.provider,
            model=price.model,
            since=price.since,
            currency=price.currency,
            input=price.input,
            output=price.output,
            cache_read=price.cache_read,
            cache_write=price.cache_write,
            source=price.source,
        )
        record(
            "price.create",
            f"{price.provider} {price.model}",
            organization_id=organization.pk,
            currency=price.currency,
            since=price.since.isoformat(),
            **{name: shown(getattr(price, name)) for name in FIELDS},
        )
    return created, True


def prices(organization: Organization) -> list[PriceVersion]:
    """Todas las versiones, por proveedor y modelo, la más nueva primero."""
    rows = PriceVersion.objects.in_organization(organization)
    return list(rows.order_by("provider", "model", "-since"))


def in_force(versions: list[PriceVersion], at: datetime) -> PriceVersion | None:
    """La que vale en ``at``: la de fecha más reciente que no sea posterior."""
    valid = [version for version in versions if version.since <= at]
    return max(valid, key=lambda version: version.since, default=None)
