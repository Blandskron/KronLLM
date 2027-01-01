"""T4-06: avisos de consumo por webhook firmado, una vez por umbral."""

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from serving import Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat, error

from catalog.prices import NANO, Price, save_price
from catalog.services import CatalogError
from catalog.webhooks import open_webhook, remove_webhook, set_webhook, signature, webhook
from config import cli
from gateway import notify
from installation.services import rotate_master_key
from tenancy.models import Organization
from usage.budgets import (
    BudgetError,
    Limit,
    delivered,
    pending,
    reserve,
    set_budget,
    settle,
)
from usage.models import BudgetAlert, RequestRecord

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def spend(mine: Organization, budget_id: object, amount: int) -> None:
    request = uuid4()
    assert reserve(mine.pk, [Limit(budget_id, "USD")], {"USD": amount}, request) is None  # type: ignore[arg-type]
    settle([RequestRecord(id=request, cost=amount, cost_source="calculated")])


def test_each_threshold_is_noted_once_a_month(mine: Organization) -> None:
    row = set_budget(mine, "10", "USD", alerts=[50, 80, 100])

    spend(mine, row.pk, 4 * NANO)
    assert not BudgetAlert.objects.across_organizations().exists()
    spend(mine, row.pk, 4 * NANO)
    spend(mine, row.pk, NANO)

    found = BudgetAlert.objects.across_organizations().order_by("threshold")
    assert [(alert.threshold, alert.spent) for alert in found] == [(50, 8 * NANO), (80, 8 * NANO)]


@pytest.mark.parametrize("alerts", [[0], [1001], [-5]])
def test_a_threshold_is_a_percentage(mine: Organization, alerts: list[int]) -> None:
    with pytest.raises(BudgetError, match="porcentaje"):
        set_budget(mine, "10", "USD", alerts=alerts)


def test_the_webhook_secret_is_shown_once_and_kept_sealed(mine: Organization) -> None:
    secret = set_webhook(mine, "https://hooks.example.com/kronllm")
    found = webhook(mine)

    assert found is not None
    assert secret.reveal().startswith("whsec_")
    assert secret.reveal() not in found.sealed
    assert open_webhook(found).reveal() == secret.reveal()
    other = set_webhook(mine, "https://hooks.example.com/otro")
    assert other.reveal() != secret.reveal()
    rotate_master_key()
    renewed = webhook(mine)
    assert renewed is not None
    assert open_webhook(renewed).reveal() == other.reveal()
    remove_webhook(mine)
    with pytest.raises(CatalogError, match="ningún webhook"):
        remove_webhook(mine)


@pytest.mark.parametrize("url", ["ftp://x", "https://user:pw@x.com/", "no es", "https://x/#a"])
def test_a_wrong_address_is_refused(mine: Organization, url: str) -> None:
    with pytest.raises(CatalogError):
        set_webhook(mine, url)


def test_the_signature_is_hmac_over_time_and_body() -> None:
    from core.secret import Secret

    found = signature(Secret("whsec_x"), 1700000000, b'{"a":1}')
    expected = hmac.new(b"whsec_x", b'1700000000.{"a":1}', hashlib.sha256).hexdigest()
    assert found == f"t=1700000000,v1={expected}"


def test_a_notice_is_taken_by_one_and_retried_later(mine: Organization) -> None:
    row = set_budget(mine, "10", "USD", alerts=[10])
    set_webhook(mine, "https://hooks.example.com/kronllm")
    spend(mine, row.pk, 2 * NANO)

    (notice,) = pending()
    assert pending() == []  # apartado un minuto para quien lo tomó
    assert notice.body == {
        "id": f"alert_{notice.id}",
        "type": "budget.threshold",
        "budget": "organización",
        "currency": "USD",
        "limit": "10",
        "spent": "2",
        "threshold": 10,
        "month": datetime.now(UTC).strftime("%Y-%m"),
    }
    delivered(notice.id, ok=False)
    alert = BudgetAlert.objects.across_organizations().get()
    assert (alert.attempts, alert.sent_at) == (1, None)
    assert alert.next_at > datetime.now(UTC) + timedelta(seconds=50)
    BudgetAlert.objects.across_organizations().update(next_at=datetime.now(UTC))
    (again,) = pending()
    delivered(again.id, ok=True)
    assert BudgetAlert.objects.across_organizations().get().sent_at is not None
    assert pending() == []


def test_without_webhook_it_stays_noted(mine: Organization) -> None:
    row = set_budget(mine, "10", "USD", alerts=[10])
    spend(mine, row.pk, 2 * NANO)
    assert pending() == []
    assert BudgetAlert.objects.across_organizations().get().sent_at is None


def test_the_server_sends_it_signed(
    serve: Serve, mine: Organization, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notify, "EVERY", 0.2)
    since = datetime.now(UTC) - timedelta(days=1)
    cent = 10_000 * NANO  # un céntimo por token
    save_price(mine, Price("nube", "modelo-real", "USD", cent, cent, None, None, "x", since))
    set_budget(mine, "1", "USD", alerts=[5])  # 9 tokens son 9 céntimos
    secret = set_webhook(mine, f"{upstream.url}/avisos")
    upstream.reply(chat(), error(500), chat())
    client = serve()

    assert client.ask(max_tokens=10).status == 200
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        hooks = [request for request in upstream.requests if request.path == "/avisos"]
        if (
            len(hooks) >= 1
            and BudgetAlert.objects.across_organizations().filter(attempts__gte=1).exists()
        ):
            break
        time.sleep(0.1)

    (first, *_) = [request for request in upstream.requests if request.path == "/avisos"]
    moment, digest = (
        part.split("=", 1)[1] for part in first.headers["x-kronllm-signature"].split(",")
    )
    signed = moment.encode() + b"." + first.body
    assert digest == hmac.new(secret.reveal().encode(), signed, hashlib.sha256).hexdigest()
    assert json.loads(first.body)["threshold"] == 5
    assert first.headers["x-kronllm-event-id"].startswith("alert_")


def test_from_the_terminal(
    mine: Organization, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("os.umask", lambda _: 0)
    assert cli.main(["webhook", "set", "https://hooks.example.com/a"]) == 0
    secret = capsys.readouterr().out.strip()
    assert secret.startswith("whsec_")
    assert cli.main(["webhook", "show"]) == 0
    assert capsys.readouterr().out == "https://hooks.example.com/a\n"
    assert cli.main(["budgets", "set", "5", "USD", "--alert", "50", "--alert", "90"]) == 0
    capsys.readouterr()
    assert cli.main(["budgets", "list"]) == 0
    assert "avisos 50% 90%" in capsys.readouterr().out
