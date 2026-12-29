"""T5-01: procesos separados y un solo worker activo (ADR-16)."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from serving import an_instance  # noqa: F401
from simultaneous import simultaneous
from upstream import Upstream, chat

from catalog.prices import NANO
from catalog.webhooks import set_webhook
from config import cli
from core.net import Outbound
from gateway import notify
from gateway.notify import WORK, Notifier
from gateway.worker import work
from tenancy.lease import hold, release
from tenancy.models import Lease, Organization
from usage.budgets import set_budget
from usage.models import BudgetAlert

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def test_one_holder_at_a_time_until_it_expires_or_leaves() -> None:
    assert hold("trabajo", "a")
    assert hold("trabajo", "a")  # renovar
    assert not hold("trabajo", "b")
    Lease.objects.filter(name="trabajo").update(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert hold("trabajo", "b")
    assert not hold("trabajo", "a")
    release("trabajo", "b")
    assert hold("trabajo", "a")


def test_many_at_once_only_one_wins() -> None:
    found = simultaneous(20, lambda number: hold("trabajo", f"p{number}"))

    assert not [result for result in found if isinstance(result, Exception)]
    assert sum(result is True for result in found) == 1


def test_the_worker_alone_sends_the_notices(
    mine: Organization, upstream: Upstream, monkeypatch: pytest.MonkeyPatch, settings: object
) -> None:
    monkeypatch.setattr(notify, "EVERY", 0.1)
    budget = set_budget(mine, "1", "USD", alerts=[10])
    BudgetAlert.objects.create(
        organization=mine,
        budget=budget,
        period_start=budget.period_start,
        threshold=10,
        spent=NANO // 5,
        next_at=datetime.now(UTC),
    )
    set_webhook(mine, f"{upstream.url}/avisos")
    upstream.always(chat())

    async def run() -> None:
        stop = asyncio.Event()
        working = asyncio.create_task(work(frozenset({f"127.0.0.1:{upstream.port}"}), stop))
        for _ in range(100):
            if any(request.path == "/avisos" for request in upstream.requests):
                break
            await asyncio.sleep(0.05)
        stop.set()
        await working

    asyncio.run(run())

    assert [request.path for request in upstream.requests] == ["/avisos"]
    assert not Lease.objects.filter(name=WORK).exists()  # al parar lo deja


def test_each_notifier_has_its_own_name() -> None:
    outbound = Outbound()
    first, second = Notifier(outbound), Notifier(outbound)

    assert first.holder != second.holder
    assert hold(WORK, first.holder)
    assert not hold(WORK, second.holder)


@pytest.mark.parametrize("role", ["all", "gateway", "worker"])
def test_serve_takes_a_role(role: str) -> None:
    options = cli._parser().parse_args(["serve", "--role", role])
    assert options.role == role
