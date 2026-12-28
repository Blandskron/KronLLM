"""Consultar el consumo de una organización."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from django.db.models import Avg, Count, F, Q, QuerySet, Sum, Value
from django.db.models.functions import Concat
from django.utils import timezone

from tenancy.models import Organization
from usage.models import RequestRecord

MAX_DAYS = 3650


class UsageError(Exception):
    """Su texto se puede enseñar a quien lo provoca."""


class By(StrEnum):
    ALIAS = "alias"
    KEY = "key"
    PROVIDER = "provider"


GROUPS: dict[By, F | Concat] = {
    By.ALIAS: F("alias"),
    By.KEY: Concat(Value("kllm_"), F("api_key__identifier")),
    By.PROVIDER: Concat(F("provider"), Value(" "), F("model")),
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
        )
        .order_by("name")
    )
    return [Total(**{**row, "average_ms": round(row["average_ms"])}) for row in found]


def requests(organization: Organization, days: int) -> Iterator[RequestRecord]:
    """De la más antigua a la más reciente."""
    rows = _since(organization, days).select_related("api_key")
    return rows.order_by("started_at", "id").iterator()
