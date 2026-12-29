"""T5-04: plazos por tipo de dato; se comprueba que desaparece."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session

from access.keys import Caller, create_key
from access.models import AttemptCounter
from audit.models import AuditEvent
from catalog.prices import NANO
from core.settings import ConfigurationError, load
from protocol.model import Usage
from tenancy.models import Organization
from tenancy.services import default_organization
from usage.budgets import set_budget
from usage.models import BudgetAlert, RequestRecord
from usage.recorder import Ended, Spent, _row, store
from usage.retention import purge

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 29, tzinfo=UTC)


def requested(organization: Organization, at: datetime) -> None:
    key, _ = create_key(organization, "app")
    caller = Caller(key.pk, organization.pk, key.project_id, str(key), None)
    spent = Spent(caller, "chat", "asistente", "nube", "m", usage=Usage(input=1, output=1))
    store([_row(spent, Ended(uuid4(), at, 200, "", 1.0, None))])


def test_what_passed_its_term_disappears_and_the_rest_stays(settings: Any) -> None:
    mine = default_organization()
    requested(mine, NOW - timedelta(days=91))
    requested(mine, NOW - timedelta(days=89))
    budget = set_budget(mine, "1", "USD")
    for sent, age in ((True, 91), (False, 91), (True, 10)):
        alert = BudgetAlert.objects.create(
            organization=mine,
            budget=budget,
            period_start=(NOW - timedelta(days=age)).date(),
            threshold=age + int(sent),
            spent=NANO,
            next_at=NOW,
            sent_at=NOW if sent else None,
        )
        BudgetAlert.objects.across_organizations().filter(pk=alert.pk).update(
            created_at=NOW - timedelta(days=age)
        )
    old = SessionStore()
    old.set_expiry(NOW - timedelta(seconds=1))
    old.create()
    fresh = SessionStore()
    fresh.set_expiry(NOW + timedelta(days=1))
    fresh.create()
    Session.objects.filter(session_key=old.session_key).update(expire_date=NOW - timedelta(1))
    Session.objects.filter(session_key=fresh.session_key).update(expire_date=NOW + timedelta(1))
    AttemptCounter.objects.create(key="a" * 64, count=1, expires_at=NOW - timedelta(minutes=1))
    AttemptCounter.objects.create(key="b" * 64, count=1, expires_at=NOW + timedelta(minutes=1))
    audited = AuditEvent.objects.count()

    gone = purge(NOW)

    assert gone == {"requests": 1, "alerts": 1, "sessions": 1, "attempts": 1}
    assert RequestRecord.objects.in_organization(mine).count() == 1
    assert BudgetAlert.objects.across_organizations().count() == 2  # el pendiente se queda
    assert list(Session.objects.values_list("session_key", flat=True)) == [fresh.session_key]
    assert AuditEvent.objects.count() == audited  # la auditoría no se borra
    assert purge(NOW) == {"requests": 0, "alerts": 0, "sessions": 0, "attempts": 0}


def test_the_term_comes_from_the_environment(settings: Any, tmp_path: Path) -> None:
    folder = str(tmp_path)
    settings.KRONLLM = load({"KRONLLM_DATA_DIR": folder, "KRONLLM_KEEP_REQUESTS_DAYS": "7"})
    mine = default_organization()
    requested(mine, NOW - timedelta(days=8))

    assert purge(NOW)["requests"] == 1


def test_by_default_ninety_days(tmp_path: Path) -> None:
    assert load({"KRONLLM_DATA_DIR": str(tmp_path)}).keep_requests_days == 90


@pytest.mark.parametrize("wrong", ["0", "-1", "3651", "siete", ""])
def test_a_wrong_term_stops_the_start(wrong: str, tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="KRONLLM_KEEP_REQUESTS_DAYS"):
        load({"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_KEEP_REQUESTS_DAYS": wrong})
