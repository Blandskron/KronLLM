"""T4-04: precios con versión. Origen y vigencia; lo desconocido no es cero."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from access.keys import Caller, create_key
from audit.models import AuditEvent
from catalog.declared import Change, apply, read
from catalog.models import PriceVersion
from catalog.prices import NANO, Price, in_force, nanos, prices, save_price, shown
from catalog.services import CatalogError
from config import cli
from protocol.model import Usage
from tenancy.models import Organization
from tenancy.services import default_organization
from usage.cost import cost
from usage.models import RequestRecord
from usage.recorder import Ended, Spent, _row, store
from usage.services import totals

pytestmark = pytest.mark.django_db
DECEMBER = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("0.59", 590_000_000), ("1", NANO), (2, 2 * NANO), ("0.000000001", 1), (" 10000 ", 10**13)],
)
def test_a_price_is_exact(text: object, expected: int) -> None:
    assert nanos(text, "input") == expected


@pytest.mark.parametrize(
    "wrong", [0.5, True, None, "", "-1", "abc", "1e-10", "0.0000000001", "10000.01", "NaN", "inf"]
)
def test_a_price_that_is_not_exact_is_refused(wrong: object) -> None:
    with pytest.raises(CatalogError, match="input"):
        nanos(wrong, "input")


def test_shown_says_it_back_without_extra_zeros() -> None:
    assert [shown(590_000_000), shown(NANO), shown(0), shown(1), shown(None)] == [
        "0.59",
        "1",
        "0",
        "0.000000001",
        "?",
    ]


def version(**amounts: int | None) -> PriceVersion:
    found = {"input": NANO, "output": 2 * NANO, "cache_read": None, "cache_write": None}
    return PriceVersion(provider="nube", model="m", currency="USD", **(found | amounts))


def spend(price: PriceVersion, kind: str = "chat", **tokens: int | None) -> int | None:
    found = {"input": 1_000_000, "cache_read": None, "cache_write": None, "output": 500_000}
    return cost(price, kind, **(found | tokens))


def test_cost_is_tokens_by_price_per_million() -> None:
    assert spend(version()) == NANO + NANO  # un millón de entrada y medio de salida
    assert spend(version(), input=0, output=0) == 0


def test_the_cache_is_priced_apart_when_there_is_a_price() -> None:
    cheap = version(cache_read=NANO // 10, cache_write=NANO * 2)
    assert spend(cheap, cache_read=500_000, cache_write=100_000) == (
        400_000 * NANO // 10**6 + 500_000 * NANO // 10**7 + 100_000 * 2 * NANO // 10**6 + NANO
    )


def test_cache_tokens_without_their_price_are_unknown_not_free() -> None:
    assert spend(version(), cache_read=10) is None
    assert spend(version(), cache_read=0) == 2 * NANO
    assert spend(version(), cache_read=None) == 2 * NANO  # sin dato: todo a precio de entrada


def test_without_tokens_the_cost_is_unknown() -> None:
    assert spend(version(), input=None) is None
    assert spend(version(), output=None) is None
    assert spend(version(), input=10, cache_read=20) is None
    assert spend(version(), "embeddings", output=None) == NANO


def test_a_fraction_is_rounded_up() -> None:
    assert spend(version(input=1, output=1), input=1, output=0) == 1


def test_the_price_in_force_is_the_latest_that_started() -> None:
    old, new = version(), version()
    old.since, new.since = DECEMBER, DECEMBER + timedelta(days=10)
    assert in_force([new, old], DECEMBER - timedelta(seconds=1)) is None
    assert in_force([new, old], DECEMBER + timedelta(days=5)) is old
    assert in_force([new, old], DECEMBER + timedelta(days=10)) is new


# --- Guardarlos


@pytest.fixture
def mine() -> Organization:
    return default_organization()


def price(**changes: Any) -> Price:
    found: dict[str, Any] = {
        "provider": "nube",
        "model": "m",
        "currency": "USD",
        "input": NANO,
        "output": 2 * NANO,
        "cache_read": None,
        "cache_write": None,
        "source": "https://example.com/precios",
        "since": DECEMBER,
    }
    return Price(**(found | changes))


def test_a_price_is_added_never_changed(mine: Organization) -> None:
    first, created = save_price(mine, price())
    again, repeated = save_price(mine, price())
    later, _ = save_price(mine, price(input=3 * NANO, since=DECEMBER + timedelta(days=1)))

    assert (created, repeated, again) == (True, False, first)
    assert [row.input for row in prices(mine)] == [3 * NANO, NANO]
    with pytest.raises(CatalogError, match="no se cambian"):
        save_price(mine, price(input=5))
    event = AuditEvent.objects.filter(action="price.create").order_by("id").last()
    assert event is not None
    assert (event.target, event.details["input"]) == ("nube m", "3")
    assert later.pk != first.pk


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"provider": "Nube"}, "provider"),
        ({"model": "con espacio"}, "model"),
        ({"currency": "usd"}, "currency"),
        ({"currency": "DOLAR"}, "currency"),
        ({"source": " "}, "source"),
        ({"since": datetime(2026, 12, 1)}, "zona"),
    ],
)
def test_a_wrong_price_is_explained(mine: Organization, changes: dict[str, Any], text: str) -> None:
    with pytest.raises(CatalogError, match=text):
        save_price(mine, price(**changes))


def test_each_organization_has_its_own(mine: Organization) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    save_price(mine, price())
    assert prices(other) == []


# --- En kronllm.toml

TOML = """
[[prices]]
provider = "nube"
model = "llama-3.3-70b"
currency = "USD"
input = "0.59"
output = "0.79"
source = "https://example.com/precios"
since = 2026-12-01
"""


def applied(mine: Organization, tmp_path: Path, text: str) -> list[tuple[str, str, Change]]:
    file = tmp_path / "kronllm.toml"
    file.write_text(text, encoding="utf-8")
    return [(row.kind, row.name, row.change) for row in apply(mine, read(file))]


def test_prices_come_from_the_file(mine: Organization, tmp_path: Path) -> None:
    assert applied(mine, tmp_path, TOML) == [("precio", "nube llama-3.3-70b", Change.CREATED)]
    assert applied(mine, tmp_path, TOML) == [("precio", "nube llama-3.3-70b", Change.SAME)]
    newer = TOML + TOML.replace("0.59", "0.5").replace("2026-12-01", "2027-01-01T00:00:00Z")
    assert [row[2] for row in applied(mine, tmp_path, newer)] == [Change.SAME, Change.CREATED]
    (row,) = [row for row in prices(mine) if row.since == DECEMBER]
    assert (row.input, row.output, row.cache_read) == (590_000_000, 790_000_000, None)


@pytest.mark.parametrize(
    ("change", "text"),
    [
        (('input = "0.59"', "input = 0.59"), "entre comillas"),
        (('source = "https://example.com/precios"\n', ""), "falta source"),
        (("since = 2026-12-01", 'since = "2026-12-01"'), "fecha sin comillas"),
        (("since = 2026-12-01", "since = 2026-12-01T00:00:00"), "zona"),
        (('currency = "USD"', 'currency = "USD"\ndiscount = "1"'), "solo admite"),
    ],
)
def test_a_wrong_price_in_the_file_says_which(
    tmp_path: Path, change: tuple[str, str], text: str
) -> None:
    file = tmp_path / "kronllm.toml"
    file.write_text(TOML.replace(*change), encoding="utf-8")
    with pytest.raises(CatalogError, match=f"precio número 1: .*{text}"):
        read(file)


# --- En el consumo


def recorded(
    mine: Organization, at: datetime, attempts: int = 1, **usage: int | None
) -> RequestRecord:
    key, _ = create_key(mine, "app")
    caller = Caller(key.pk, mine.pk, key.project_id, str(key), None)
    found = {"input": 1_000_000, "output": 1_000_000} | usage
    spent = Spent(caller, "chat", "asistente", "nube", "m", usage=Usage(**found), attempts=attempts)
    ended = Ended(uuid4(), at, 200, "", 10.0, None)
    row = _row(spent, ended)
    store([row])
    return RequestRecord.objects.in_organization(mine).get(pk=row.pk)


def test_each_request_keeps_the_price_it_was_charged_with(mine: Organization) -> None:
    now = datetime.now(UTC)
    first, _ = save_price(mine, price(since=now - timedelta(days=2)))
    before = recorded(mine, now - timedelta(days=3))
    charged = recorded(mine, now - timedelta(days=1))
    save_price(mine, price(input=10 * NANO, since=now - timedelta(hours=1)))
    later = recorded(mine, now)

    assert (before.price, before.cost, before.cost_source) == (None, None, "unknown")
    assert (charged.price_id, charged.cost, charged.cost_source) == (
        first.pk,
        3 * NANO,
        "calculated",
    )
    assert later.cost == 12 * NANO
    charged.refresh_from_db()
    assert charged.cost == 3 * NANO  # un precio nuevo no reescribe el pasado


def test_what_was_not_sent_cost_nothing(mine: Organization) -> None:
    row = recorded(mine, datetime.now(UTC), attempts=0, input=None, output=None)
    assert (row.cost, row.cost_source) == (0, "calculated")


def test_totals_add_cost_by_currency_and_count_the_unknown(mine: Organization) -> None:
    now = datetime.now(UTC)
    save_price(mine, price(since=now - timedelta(days=1)))
    recorded(mine, now)
    recorded(mine, now)
    recorded(mine, now, output=None)

    (total,) = totals(mine, 1)

    assert (total.costs, total.unpriced) == ({"USD": "6"}, 1)


type Order = Callable[..., tuple[int, str, str]]


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Order:
    monkeypatch.setattr("os.umask", lambda _: 0)

    def run(*arguments: str) -> tuple[int, str, str]:
        code = cli.main(list(arguments))
        return code, *capsys.readouterr()

    return run


def test_from_the_terminal(order: Order, mine: Organization) -> None:
    assert "Sin precios" in order("prices")[2]
    now = datetime.now(UTC)
    save_price(mine, price(since=now - timedelta(days=1), cache_read=NANO // 2))
    recorded(mine, now)

    code, output, _ = order("prices")
    assert code == 0
    assert "nube m  desde" in output
    assert "input=1 output=2 cache_read=0.5 cache_write=?" in output
    assert "https://example.com/precios" in output
    (row,) = [json.loads(line) for line in order("usage", "--each")[1].splitlines()]
    assert (row["cost"], row["currency"], row["cost_source"]) == ("3", "USD", "calculated")
    assert order("usage")[1].splitlines()[1].endswith("3 USD")
