"""Consultar el consumo de una organización."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

from django.db.models import Avg, Count, F, Q, QuerySet, Sum, Value
from django.db.models.functions import Concat
from django.utils import timezone

from catalog.prices import shown
from tenancy.models import Organization
from usage.models import RequestRecord

MAX_DAYS = 3650


class UsageError(Exception):
    """Su texto se puede enseñar a quien lo provoca."""


class By(StrEnum):
    ALIAS = "alias"
    KEY = "key"
    PROVIDER = "provider"
    PROJECT = "project"


GROUPS: dict[By, F | Concat] = {
    By.ALIAS: F("alias"),
    By.KEY: Concat(Value("kllm_"), F("api_key__identifier")),
    By.PROVIDER: Concat(F("provider"), Value(" "), F("model")),
    By.PROJECT: F("project__slug"),
}


@dataclass(frozen=True)
class Total:
    """Solo suma lo que informó el proveedor. ``unknown`` dice en cuántas no hay dato."""

    name: str
    requests: int
    failed: int
    unknown: int
    input_tokens: int
    output_tokens: int
    average_ms: int
    # T4-04: lo que costó, por moneda, en texto decimal exacto; y en cuántas no se sabe.
    unpriced: int = 0
    costs: dict[str, str] = field(default_factory=dict)


def _since(organization: Organization, days: int) -> QuerySet[RequestRecord]:
    if not 0 < days <= MAX_DAYS:
        raise UsageError(f"los días van de 1 a {MAX_DAYS}")
    rows = RequestRecord.objects.in_organization(organization)
    return rows.filter(started_at__gte=timezone.now() - timedelta(days=days))


def totals(organization: Organization, days: int, by: By = By.ALIAS) -> list[Total]:
    found = (
        _since(organization, days)
        .annotate(name=GROUPS[by])
        .values("name")
        .annotate(
            requests=Count("id"),
            failed=Count("id", filter=~Q(code="")),
            unknown=Count("id", filter=Q(input_tokens=None) | Q(output_tokens=None)),
            input_tokens=Sum("input_tokens", default=0),
            output_tokens=Sum("output_tokens", default=0),
            average_ms=Avg("duration_ms"),
            unpriced=Count("id", filter=Q(cost=None)),
        )
        .order_by("name")
    )
    costs: dict[str, dict[str, str]] = {}
    priced = (
        _since(organization, days)
        .filter(cost__isnull=False, price__isnull=False)
        .annotate(name=GROUPS[by])
        .values("name", "price__currency")
        .annotate(amount=Sum("cost"))
        .order_by("name", "price__currency")
    )
    for row in priced:
        costs.setdefault(row["name"], {})[row["price__currency"]] = shown(row["amount"])
    return [
        Total(
            **{**row, "average_ms": round(row["average_ms"]), "costs": costs.get(row["name"], {})}
        )
        for row in found
    ]


def requests(organization: Organization, days: int) -> Iterator[RequestRecord]:
    """De la más antigua a la más reciente."""
    rows = _since(organization, days).select_related("api_key", "price")
    return rows.order_by("started_at", "id").iterator()
