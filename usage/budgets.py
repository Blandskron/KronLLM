"""Presupuestos con reserva previa (T4-05). Exactos en SQLite y PostgreSQL.

1. **Reservar** antes de enviar: el mayor costo posible, en una sentencia condicional por nivel,
   todas en una transacción. Si un nivel no llega, ninguno queda reservado.
2. **Liquidar** al guardar la petición, con su costo real; si no se sabe, con lo reservado
   (``estimated``).
3. Una reserva abandonada caduca y se liquida como ``estimated`` en la siguiente reserva.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from django.db import close_old_connections, connections, transaction
from django.db.models import F, Sum, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from access.keys import Caller
from access.models import ApiKey
from audit.services import record
from catalog.models import PriceVersion, Webhook
from catalog.prices import CURRENCY, in_force, nanos, shown
from catalog.webhooks import open_webhook
from core.cipher import CannotOpen, UnknownKey
from core.master_key import MasterKeyError
from core.secret import Secret
from tenancy.models import Organization, Project
from usage.cost import cost
from usage.models import Budget, BudgetAlert, RequestRecord, Reservation

LIFETIME = timedelta(minutes=15)
# T4-06: sin decir otra cosa, se avisa al 80 % y al 100 %. Hasta el 1000 %: el real puede pasar.
DEFAULT_ALERTS = (80, 100)
MOST_ALERT = 1000
# Sin max_tokens ni max_output_tokens declarado, se reserva esta salida. El costo real puede
# superarla: se liquida el real.
DEFAULT_OUTPUT = 4096


class BudgetError(Exception):
    """Su texto se puede enseñar a quien lo provoca."""


def month(at: datetime) -> date:
    return at.astimezone(UTC).date().replace(day=1)


def _scope(project: Project | None, key: ApiKey | None) -> str:
    if project is not None and key is not None:
        raise BudgetError("un presupuesto es de la organización, de un proyecto o de una clave")
    if project is not None:
        return f"project:{project.pk}"
    if key is not None:
        return f"key:{key.pk}"
    return "organization"


# --- Administrar


def set_budget(
    organization: Organization,
    amount: str,
    currency: str,
    *,
    project: Project | None = None,
    key: ApiKey | None = None,
    alerts: Sequence[int] = DEFAULT_ALERTS,
) -> Budget:
    """Crea o cambia el límite mensual. Lo gastado este mes se conserva."""
    if not all(isinstance(value, int) and 1 <= value <= MOST_ALERT for value in alerts):
        raise BudgetError(f"un aviso es un porcentaje del límite, de 1 a {MOST_ALERT}")
    alerts = sorted(set(alerts))
    if not CURRENCY.fullmatch(currency):
        raise BudgetError('la moneda es el código de tres letras, como "USD"')
    try:
        limit = nanos(amount, "el importe")
    except Exception as error:
        raise BudgetError(str(error)) from None
    scope = _scope(project, key)
    with transaction.atomic():
        found, created = Budget.objects.in_organization(organization).get_or_create(
            scope=scope,
            currency=currency,
            defaults={
                "organization": organization,
                "project": project,
                "api_key": key,
                "limit": limit,
                "period_start": month(timezone.now()),
                "alerts": alerts,
            },
        )
        if not created:
            found.limit, found.alerts = limit, alerts
            found.save(update_fields=["limit", "alerts"])
        record(
            "budget.set", scope, organization_id=organization.pk, currency=currency, limit=amount
        )
    return found


def remove_budget(
    organization: Organization,
    currency: str,
    *,
    project: Project | None = None,
    key: ApiKey | None = None,
) -> None:
    scope = _scope(project, key)
    with transaction.atomic():
        found = Budget.objects.in_organization(organization).filter(scope=scope, currency=currency)
        if not found.delete()[0]:
            raise BudgetError("no hay un presupuesto así: «kronllm budgets list»")
        record("budget.remove", scope, organization_id=organization.pk, currency=currency)


def budgets(organization: Organization) -> list[Budget]:
    rows = Budget.objects.in_organization(organization).select_related("project", "api_key")
    return list(rows.order_by("scope", "currency"))


def describe(row: Budget) -> str:
    if row.project is not None:
        return f"proyecto {row.project.slug}"
    if row.api_key is not None:
        return f"clave {row.api_key}"
    return "organización"


# --- Lo que el servidor tiene en memoria


@dataclass(frozen=True)
class Limit:
    id: UUID
    currency: str


@dataclass(frozen=True)
class Budgets:
    """Inmutable. Qué presupuestos tocan a cada clave y los precios de su organización."""

    by_scope: Mapping[tuple[UUID, str], tuple[Limit, ...]] = field(default_factory=dict)
    prices: Mapping[tuple[UUID, str, str], tuple[PriceVersion, ...]] = field(default_factory=dict)

    def applying(self, caller: Caller) -> tuple[Limit, ...]:
        org = caller.organization_id
        return (
            *self.by_scope.get((org, "organization"), ()),
            *self.by_scope.get((org, f"project:{caller.project_id}"), ()),
            *self.by_scope.get((org, f"key:{caller.key_id}"), ()),
        )

    def price(self, organization: UUID, provider: str, model: str) -> PriceVersion | None:
        versions = list(self.prices.get((organization, provider, model), ()))
        return in_force(versions, timezone.now())


def load_budgets() -> Budgets:
    found: dict[tuple[UUID, str], list[Limit]] = {}
    for row in Budget.objects.across_organizations().order_by("scope", "currency"):
        found.setdefault((row.organization_id, row.scope), []).append(Limit(row.pk, row.currency))
    if not found:
        return Budgets()
    organizations = {org for org, _ in found}
    prices: dict[tuple[UUID, str, str], list[PriceVersion]] = {}
    rows = PriceVersion.objects.across_organizations().filter(organization_id__in=organizations)
    for version in rows:
        key = (version.organization_id, version.provider, version.model)
        prices.setdefault(key, []).append(version)
    return Budgets(
        {key: tuple(value) for key, value in found.items()},
        {key: tuple(value) for key, value in prices.items()},
    )


def most(price: PriceVersion, kind: str, input_tokens: int, output_tokens: int) -> int | None:
    """El costo de una petición con esos tokens, contando toda la entrada sin caché."""
    return cost(
        price,
        kind,
        input=input_tokens,
        cache_read=None,
        cache_write=None,
        output=output_tokens,
    )


# --- Reservar y liquidar


def reserve(
    organization_id: UUID, limits: Sequence[Limit], amounts: Mapping[str, int], request_id: UUID
) -> Limit | None:
    """Aparta ``amounts[moneda]`` de cada presupuesto. Devuelve el que no llega, o ``None``."""
    now = timezone.now()
    with transaction.atomic():
        for limit in limits:
            _expire(limit.id, now)
            current = month(now)
            rows = Budget.objects.across_organizations().filter(pk=limit.id)
            rows.filter(period_start__lt=current).update(period_start=current, spent=0, reserved=0)
            amount = amounts[limit.currency]
            done = rows.filter(limit__gte=F("spent") + F("reserved") + amount).update(
                reserved=F("reserved") + amount
            )
            if not done:
                transaction.set_rollback(True)
                return limit
            Reservation.objects.create(
                organization_id=organization_id,
                budget_id=limit.id,
                request_id=request_id,
                amount=amount,
                expires_at=now + LIFETIME,
            )
    return None


def reserve_in_thread(
    organization_id: UUID, limits: Sequence[Limit], amounts: Mapping[str, int], request_id: UUID
) -> Limit | None:
    """Desde el hilo del servidor que reserva: fuera de Django, nadie descarta una conexión rota."""
    close_old_connections()
    return reserve(organization_id, limits, amounts, request_id)


def close_connection() -> None:
    """La del hilo que reserva, al parar el servidor."""
    connections.close_all()


def _expire(budget_id: UUID, now: datetime) -> None:
    old = Reservation.objects.across_organizations().filter(budget_id=budget_id, expires_at__lt=now)
    total = old.aggregate(total=Sum("amount"))["total"]
    if total is None:
        return
    old.delete()
    Budget.objects.across_organizations().filter(pk=budget_id).update(
        reserved=Greatest(F("reserved") - total, Value(0)), spent=F("spent") + total
    )


def settle(rows: Sequence[RequestRecord]) -> None:
    """En la transacción que guarda las peticiones: lo reservado pasa a gastado."""
    by_request = {row.id: row for row in rows}
    found = list(Reservation.objects.across_organizations().filter(request_id__in=list(by_request)))
    for reservation in found:
        row = by_request[reservation.request_id]
        if row.cost is None:
            row.cost, row.cost_source = reservation.amount, "estimated"
        Budget.objects.across_organizations().filter(pk=reservation.budget_id).update(
            reserved=Greatest(F("reserved") - reservation.amount, Value(0)),
            spent=F("spent") + row.cost,
        )
    if found:
        Reservation.objects.across_organizations().filter(
            pk__in=[reservation.pk for reservation in found]
        ).delete()
        _alert({reservation.budget_id for reservation in found})


def _alert(budget_ids: set[UUID]) -> None:
    """Anota cada umbral que el gasto ya alcanzó. La restricción única hace que sea una vez."""
    now = timezone.now()
    for row in Budget.objects.across_organizations().filter(pk__in=budget_ids):
        reached = [value for value in row.alerts if row.spent * 100 >= row.limit * value]
        for threshold in reached:
            BudgetAlert.objects.across_organizations().get_or_create(
                budget=row,
                period_start=row.period_start,
                threshold=threshold,
                defaults={
                    "organization_id": row.organization_id,
                    "spent": row.spent,
                    "next_at": now,
                },
            )


# --- Enviar los avisos (T4-06)

TRIES = 5
LEASE = timedelta(minutes=1)


@dataclass(frozen=True)
class Notice:
    """Un aviso listo para enviar: adónde, con qué secreto y qué dice."""

    id: int
    url: str
    secret: Secret[str]
    body: dict[str, object]


def pending(most_at_once: int = 50) -> list[Notice]:
    """Los que toca enviar, apartados un minuto para este proceso: otro no los repite."""
    close_old_connections()
    now = timezone.now()
    found: list[Notice] = []
    due = BudgetAlert.objects.across_organizations().filter(
        sent_at=None, attempts__lt=TRIES, next_at__lte=now
    )
    for alert in due.select_related("budget__project", "budget__api_key")[:most_at_once]:
        taken = BudgetAlert.objects.across_organizations().filter(
            pk=alert.pk, next_at=alert.next_at, sent_at=None
        )
        if not taken.update(next_at=now + LEASE):
            continue
        hook = (
            Webhook.objects.across_organizations()
            .filter(organization_id=alert.organization_id)
            .first()
        )
        if hook is None:
            continue  # sin webhook se queda anotado, sin enviar
        row = alert.budget
        body: dict[str, object] = {
            "id": f"alert_{alert.pk}",
            "type": "budget.threshold",
            "budget": describe(row),
            "currency": row.currency,
            "limit": shown(row.limit),
            "spent": shown(alert.spent),
            "threshold": alert.threshold,
            "month": alert.period_start.strftime("%Y-%m"),
        }
        try:
            secret = open_webhook(hook)
        except CannotOpen, UnknownKey, MasterKeyError:
            continue  # sin secreto legible no se firma: espera a que se vuelva a poner el webhook
        found.append(Notice(alert.pk, hook.url, secret, body))
    return found


def delivered(notice_id: int, *, ok: bool) -> None:
    """Si falló, otro intento más tarde: 1, 2, 4 y 8 minutos."""
    close_old_connections()
    rows = BudgetAlert.objects.across_organizations().filter(pk=notice_id)
    alert = rows.first()
    if alert is None:
        return
    if ok:
        rows.update(sent_at=timezone.now(), attempts=F("attempts") + 1)
        return
    wait = timedelta(minutes=2**alert.attempts)
    rows.update(attempts=F("attempts") + 1, next_at=timezone.now() + wait)
