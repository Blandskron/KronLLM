"""T4-05: presupuestos con reserva previa. Exactos en SQLite y PostgreSQL."""

import time
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from serving import Serve, a_server, an_instance  # noqa: F401
from simultaneous import simultaneous
from upstream import Upstream, chat

from access.keys import create_key, load_keys
from catalog.prices import NANO, Price, save_price
from tenancy.models import Organization
from tenancy.services import create_project
from usage.budgets import (
    BudgetError,
    Budgets,
    Limit,
    budgets,
    load_budgets,
    remove_budget,
    reserve,
    set_budget,
    settle,
)
from usage.models import Budget, RequestRecord, Reservation

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def limit(row: Budget) -> Limit:
    return Limit(row.pk, row.currency)


def fresh(row: Budget) -> Budget:
    return Budget.objects.across_organizations().get(pk=row.pk)


def test_a_budget_per_level_and_currency(mine: Organization) -> None:
    web = create_project(mine, "web")
    key, _ = create_key(mine, "app")
    whole = set_budget(mine, "50", "USD")
    set_budget(mine, "10", "USD", project=web)
    set_budget(mine, "1.5", "USD", key=key)
    again = set_budget(mine, "60", "USD")

    assert again.pk == whole.pk
    assert sorted((row.scope.split(":")[0], row.limit) for row in budgets(mine)) == [
        ("key", 1_500_000_000),
        ("organization", 60 * NANO),
        ("project", 10 * NANO),
    ]
    remove_budget(mine, "USD", project=web)
    with pytest.raises(BudgetError, match="budgets list"):
        remove_budget(mine, "USD", project=web)


@pytest.mark.parametrize(("amount", "currency"), [("50", "usd"), ("-1", "USD"), ("x", "USD")])
def test_a_wrong_budget_is_explained(mine: Organization, amount: str, currency: str) -> None:
    with pytest.raises(BudgetError):
        set_budget(mine, amount, currency)


def test_a_reservation_takes_all_levels_or_none(mine: Organization) -> None:
    key, _ = create_key(mine, "app")
    whole = set_budget(mine, "10", "USD")
    own = set_budget(mine, "3", "USD", key=key)
    both = [limit(whole), limit(own)]

    assert reserve(mine.pk, both, {"USD": 2 * NANO}, uuid4()) is None
    refused = reserve(mine.pk, both, {"USD": 2 * NANO}, uuid4())

    assert refused == limit(own)
    assert (fresh(whole).reserved, fresh(own).reserved) == (2 * NANO, 2 * NANO)
    assert Reservation.objects.across_organizations().count() == 2


def test_settling_moves_what_was_reserved_to_what_was_spent(mine: Organization) -> None:
    whole = set_budget(mine, "10", "USD")
    known, unknown = uuid4(), uuid4()
    reserve(mine.pk, [limit(whole)], {"USD": 2 * NANO}, known)
    reserve(mine.pk, [limit(whole)], {"USD": 3 * NANO}, unknown)
    rows = [
        RequestRecord(id=known, cost=NANO, cost_source="calculated"),
        RequestRecord(id=unknown, cost=None, cost_source="unknown"),
    ]

    settle(rows)

    assert (fresh(whole).spent, fresh(whole).reserved) == (4 * NANO, 0)
    assert (rows[1].cost, rows[1].cost_source) == (3 * NANO, "estimated")
    assert not Reservation.objects.across_organizations().exists()


def test_an_abandoned_reservation_expires_as_estimated(mine: Organization) -> None:
    whole = set_budget(mine, "10", "USD")
    reserve(mine.pk, [limit(whole)], {"USD": 4 * NANO}, uuid4())
    Reservation.objects.across_organizations().update(
        expires_at=datetime.now(UTC) - timedelta(seconds=1)
    )

    assert reserve(mine.pk, [limit(whole)], {"USD": NANO}, uuid4()) is None
    assert (fresh(whole).spent, fresh(whole).reserved) == (4 * NANO, NANO)


def test_a_new_month_starts_from_zero(mine: Organization) -> None:
    whole = set_budget(mine, "1", "USD")
    Budget.objects.across_organizations().update(spent=NANO, period_start=date(2020, 1, 1))

    assert reserve(mine.pk, [limit(whole)], {"USD": NANO}, uuid4()) is None
    assert fresh(whole).spent == 0
    assert fresh(whole).period_start.day == 1


def test_simultaneous_reservations_never_go_over(mine: Organization) -> None:
    whole = set_budget(mine, "10", "USD")

    found = simultaneous(30, lambda _: reserve(mine.pk, [limit(whole)], {"USD": NANO}, uuid4()))

    assert not [result for result in found if isinstance(result, Exception)]
    assert sum(result is None for result in found) == 10
    assert fresh(whole).reserved == 10 * NANO


def test_the_snapshot_says_which_apply_and_the_prices(mine: Organization) -> None:
    key, secret = create_key(mine, "app")
    _, other = create_key(mine, "otra")
    whole = set_budget(mine, "10", "USD")
    own = set_budget(mine, "1", "USD", key=key)
    since = datetime.now(UTC) - timedelta(days=1)
    save_price(mine, Price("nube", "modelo-real", "USD", NANO, NANO, None, None, "x", since))
    keys = load_keys()

    found = load_budgets()

    mine_caller, other_caller = (keys.find(text) for text in (secret.reveal(), other.reveal()))
    assert mine_caller is not None
    assert other_caller is not None
    assert set(found.applying(mine_caller)) == {limit(whole), limit(own)}
    assert found.applying(other_caller) == (limit(whole),)
    assert found.price(mine.pk, "nube", "modelo-real") is not None
    assert found.price(mine.pk, "nube", "otro") is None
    assert Budgets().applying(mine_caller) == ()


# --- En el servidor


def priced(mine: Organization, per_million: int = NANO) -> None:
    since = datetime.now(UTC) - timedelta(days=1)
    price = Price("nube", "modelo-real", "USD", per_million, per_million, None, None, "x", since)
    save_price(mine, price)


def test_without_budget_nothing_changes(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    upstream.always(chat())
    assert serve().ask().status == 200


def test_a_request_that_would_go_over_is_refused_before_sending(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    priced(mine)
    set_budget(mine, "0.001", "USD")  # 4096 tokens de salida a 1 por millón ya no caben
    upstream.always(chat())

    refused = serve().ask()

    assert (refused.status, refused.error["code"]) == (429, "budget_exceeded")
    assert refused.headers["x-should-retry"] == "false"
    assert upstream.requests == []


def test_max_tokens_bounds_the_reservation_and_the_real_cost_is_settled(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    priced(mine, 1000 * NANO)  # mil por millón: un token es una milésima
    whole = set_budget(mine, "0.1", "USD")
    upstream.always(chat())
    client = serve()

    assert client.ask(max_tokens=10).status == 200
    deadline = time.monotonic() + 10
    while fresh(whole).reserved and time.monotonic() < deadline:
        time.sleep(0.1)

    row = RequestRecord.objects.in_organization(mine).get()
    assert (row.cost_source, row.cost) == ("calculated", 9 * NANO // 1000)  # 7 + 2 tokens
    assert (fresh(whole).reserved, fresh(whole).spent) == (0, row.cost)


def test_with_a_budget_a_destination_without_price_is_not_used(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    set_budget(mine, "10", "USD")
    upstream.always(chat())

    refused = serve().ask()

    assert (refused.status, refused.error["code"]) == (503, "budget_unpriced")
    assert upstream.requests == []
