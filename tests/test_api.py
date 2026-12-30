"""T4-08: la API de administración. Lo mismo que la consola, con un token de una persona, y la
auditoría con filtros y exportación (SECURITY.md, A-12, A-18 y A-26)."""

import csv
import io
import json
from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from access.keys import create_key
from access.members import TERMINAL, grant, revoke
from access.models import AdminToken, ApiKey, User
from access.services import NewUser
from access.tokens import authenticate, create_token, revoke_token
from audit.models import AuditEvent
from audit.services import Actor, acting
from catalog.models import Provider
from catalog.services import open_credential
from installation.services import install_from_terminal
from tenancy.models import Organization
from tenancy.services import default_organization

pytestmark = [pytest.mark.django_db, pytest.mark.urls("config.urls")]
PASSWORD = "caballo-grapa-bateria"
CREDENTIAL = "sk-credencial-de-la-api"
DEFAULT = "/api/v1/organizations/default"


@pytest.fixture
def owner() -> User:
    return install_from_terminal(NewUser("ana@example.com", PASSWORD, "Ana"))


@pytest.fixture
def token(owner: User) -> str:
    with acting(Actor.TERMINAL):
        return create_token(owner, "guion")[1].reveal()


def call(client: Client, method: str, path: str, token: str | None, body: Any = None) -> Any:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    data = None if body is None else json.dumps(body)
    return client.generic(method, path, data or "", "application/json", headers=headers)


def member(email: str, role: str, organization: Organization | None = None) -> str:
    user = User.objects.create_user(email, PASSWORD)
    grant(TERMINAL, organization or default_organization(), email, role)
    with acting(Actor.TERMINAL):
        return create_token(user, "suyo")[1].reveal()


def test_the_default_organization_is_called_default() -> None:
    assert default_organization().slug == "default"


def test_only_an_admin_token_opens_it(client: Client, owner: User, token: str) -> None:
    for wrong in (None, "", "klat_mal", token + "x", token.replace("klat_", "kllm_")):
        answer = call(client, "GET", "/api/v1/organizations", wrong)
        assert answer.status_code == 401
        assert answer.json()["error"]["code"] == "invalid_admin_token"
        assert answer["WWW-Authenticate"].startswith("Bearer")
    application = create_key(default_organization(), "web")[1].reveal()
    assert call(client, "GET", "/api/v1/organizations", application).status_code == 401
    # La sesión de la consola no sirve aquí: así no hay CSRF que temer.
    client.post("/login/", {"email": "ana@example.com", "password": PASSWORD})
    assert client.get("/api/v1/organizations").status_code == 401
    assert call(client, "GET", "/api/v1/organizations", token).status_code == 200


def test_a_token_stops_when_its_account_or_itself_does(
    client: Client, owner: User, token: str
) -> None:
    assert authenticate(token) == owner
    with acting(Actor.TERMINAL):
        revoke_token(owner, token[:17])
    assert authenticate(token) is None
    with acting(Actor.TERMINAL):
        fresh = create_token(owner, "otro", 7)[1].reveal()
    AdminToken.objects.filter(name="otro").update(expires_at=timezone.now() - timedelta(seconds=1))
    assert authenticate(fresh) is None
    with acting(Actor.TERMINAL):
        last = create_token(owner, "último")[1].reveal()
    User.objects.filter(pk=owner.pk).update(is_active=False)
    assert call(client, "GET", "/api/v1/organizations", last).status_code == 401


def test_tokens_always_expire_and_are_only_kept_as_a_hash(owner: User) -> None:
    with acting(Actor.TERMINAL):
        row, secret = create_token(owner, "guion", 90)
        for days in (0, 1, 365):
            with pytest.raises(Exception, match="caduca"):
                create_token(owner, "guion", days)
    assert secret.reveal() not in json.dumps(list(AdminToken.objects.values()), default=str)
    assert row.expires_at - timezone.now() > timedelta(days=89)
    event = AuditEvent.objects.get(action="admin_token.create")
    assert event.target == str(row)
    assert secret.reveal() not in json.dumps(event.details)


def test_the_organizations_a_person_sees(client: Client, owner: User, token: str) -> None:
    other = Organization.objects.create(name="Otra", slug="otra")
    mine = call(client, "GET", "/api/v1/organizations", token).json()["organizations"]
    assert [row["slug"] for row in mine] == ["default", "otra"]
    viewer = member("vera@example.com", "viewer", other)
    seen = call(client, "GET", "/api/v1/organizations", viewer).json()["organizations"]
    assert seen == [
        {
            "slug": "otra",
            "name": "Otra",
            "default": False,
            "permissions": ["organization.read", "organization.usage"],
        }
    ]
    # Lo que no puede ver no existe; lo que ve sin permiso, 403.
    assert call(client, "GET", f"{DEFAULT}/providers", viewer).status_code == 404
    assert call(client, "GET", "/api/v1/organizations/nada/providers", token).status_code == 404
    answer = call(client, "PUT", "/api/v1/organizations/otra/aliases/chat", viewer, {})
    assert answer.status_code == 403
    assert answer.json()["error"]["code"] == "forbidden"


def test_a_role_taken_away_is_noticed_at_once(client: Client, owner: User) -> None:
    developer = member("dani@example.com", "developer")
    assert call(client, "GET", f"{DEFAULT}/keys", developer).status_code == 200
    revoke(TERMINAL, default_organization(), "dani@example.com")
    assert call(client, "GET", f"{DEFAULT}/keys", developer).status_code == 404


def test_the_first_response_without_a_console(client: Client, owner: User, token: str) -> None:
    client = Client(enforce_csrf_checks=True)
    saved = call(
        client,
        "PUT",
        f"{DEFAULT}/providers/nube",
        token,
        {
            "kind": "openai-compatible",
            "base_url": "https://llm.example.com/v1",
            "credential": CREDENTIAL,
        },
    )
    assert saved.status_code == 200, saved.content
    assert CREDENTIAL not in saved.content.decode()
    assert saved.json()["boundary"] == "external"
    row = Provider.objects.in_organization(default_organization()).get(name="nube")
    stored = open_credential(row)
    assert stored is not None
    assert stored.reveal() == CREDENTIAL
    listed = call(client, "GET", f"{DEFAULT}/providers", token)
    assert [p["name"] for p in listed.json()["providers"]] == ["nube"]
    assert CREDENTIAL not in listed.content.decode()

    alias = call(
        client, "PUT", f"{DEFAULT}/aliases/chat", token, {"provider": "nube", "model": "m"}
    )
    assert alias.json() == {
        "name": "chat",
        "revision": 1,
        "destinations": [{"provider": "nube", "model": "m", "priority": 1, "weight": 1}],
    }
    assert call(client, "GET", f"{DEFAULT}/aliases", token).json()["aliases"] == [alias.json()]

    created = call(client, "POST", f"{DEFAULT}/keys", token, {"name": "web"})
    assert created.status_code == 201
    key = created.json()["key"]
    assert key.startswith("kllm_")
    listed_keys = call(client, "GET", f"{DEFAULT}/keys", token)
    assert key not in listed_keys.content.decode()
    identifier = created.json()["identifier"]
    revoked = call(client, "POST", f"{DEFAULT}/keys/{identifier}/revoke", token)
    assert revoked.json()["state"] == "revoked"
    assert ApiKey.objects.in_organization(default_organization()).get().revoked_at

    by = {"by": str(owner.pk)}
    for action in ("provider.create", "credential.set", "alias.create", "api_key.create"):
        event = AuditEvent.objects.get(action=action)
        assert event.actor == "api"
        assert event.details.items() >= by.items()


def test_mistakes_come_back_as_errors(client: Client, owner: User, token: str) -> None:
    bad = call(client, "PUT", f"{DEFAULT}/providers/nube", token, {"kind": "no-existe"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "invalid_provider"
    raw = client.generic(
        "PUT",
        f"{DEFAULT}/aliases/chat",
        "{",
        "application/json",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert raw.json()["error"]["code"] == "invalid_json"
    assert call(client, "PUT", f"{DEFAULT}/aliases/chat", token, []).status_code == 400
    assert call(client, "POST", f"{DEFAULT}/keys", token, {"name": 3}).status_code == 400
    assert call(client, "POST", f"{DEFAULT}/keys/kllm_nada/revoke", token).status_code == 404
    assert call(client, "POST", f"{DEFAULT}/providers/nada/check", token).status_code == 404
    wrong = call(client, "DELETE", f"{DEFAULT}/keys", token)
    assert wrong.status_code == 405
    assert wrong["Allow"] == "GET, POST"
    for query in ("days=0", "days=400", "days=x", "by=nadie"):
        assert call(client, "GET", f"{DEFAULT}/usage?{query}", token).status_code == 400


def test_usage(client: Client, owner: User, token: str) -> None:
    answer = call(client, "GET", f"{DEFAULT}/usage?days=7&by=provider", token)
    assert answer.json() == {"days": 7, "by": "provider", "usage": []}


def _events(owner: User) -> None:
    with acting(Actor.TERMINAL):
        for name in ("uno", "dos", "=HYPERLINK(1)"):
            create_key(default_organization(), name)
        create_token(owner, "guion")


def test_the_audit_with_filters_and_pages(client: Client, owner: User, token: str) -> None:
    _events(owner)
    page = call(client, "GET", f"{DEFAULT}/audit?action=api_key.create&limit=2", token).json()
    assert [e["details"]["name"] for e in page["events"]] == ["uno", "dos"]
    rest = call(client, "GET", f"{DEFAULT}/audit?action=api_key.create&after={page['next']}", token)
    assert [e["details"]["name"] for e in rest.json()["events"]] == ["=HYPERLINK(1)"]
    assert rest.json()["next"] is None
    # Los tokens son de la instancia: no salen en la de una organización.
    actions = {e["action"] for e in call(client, "GET", f"{DEFAULT}/audit", token).json()["events"]}
    assert "admin_token.create" not in actions
    future = call(client, "GET", f"{DEFAULT}/audit?since=2999-01-01", token).json()
    assert future["events"] == []
    past = call(client, "GET", f"{DEFAULT}/audit?until=2000-01-01T00:00:00Z", token).json()
    assert past["events"] == []
    for query in ("since=ayer", "after=nada", "limit=0", "format=xml"):
        assert call(client, "GET", f"{DEFAULT}/audit?{query}", token).status_code == 400


def test_the_audit_exports_without_formulas(client: Client, owner: User, token: str) -> None:
    _events(owner)
    answer = call(client, "GET", f"{DEFAULT}/audit?format=csv&action=api_key.create", token)
    assert answer["Content-Disposition"] == 'attachment; filename="kronllm-audit-default.csv"'
    rows = list(csv.DictReader(io.StringIO(b"".join(answer.streaming_content).decode())))
    assert [json.loads(row["details"])["name"] for row in rows] == ["uno", "dos", "=HYPERLINK(1)"]
    assert all(not row["target"].startswith("=") for row in rows)
    lines = b"".join(
        call(client, "GET", f"{DEFAULT}/audit?format=jsonl&actor=terminal", token).streaming_content
    ).splitlines()
    assert {json.loads(line)["actor"] for line in lines} == {"terminal"}


def test_the_instance_audit_is_the_owners(client: Client, owner: User, token: str) -> None:
    _events(owner)
    everything = call(client, "GET", "/api/v1/audit?action=admin_token.create", token).json()
    assert len(everything["events"]) == 2
    only = call(client, "GET", "/api/v1/audit?organization=default", token).json()["events"]
    assert {e["organization_id"] for e in only} == {str(default_organization().pk)}
    admin = member("ada@example.com", "admin")
    assert call(client, "GET", f"{DEFAULT}/audit", admin).status_code == 200
    assert call(client, "GET", "/api/v1/audit", admin).status_code == 403


def test_the_console_gives_and_takes_tokens(client: Client, owner: User) -> None:
    client.post("/login/", {"email": "ana@example.com", "password": PASSWORD})
    page = client.post("/tokens/", {"name": "guion", "days": "30"})
    assert page.status_code == 200
    token = AdminToken.objects.get()
    secret = page.content.decode().split("<code>klat_")[1].split("</code>")[0]
    secret = f"klat_{secret}"
    assert secret.startswith(f"{token}_")
    assert authenticate(secret) == owner
    assert secret not in client.get("/tokens/").content.decode()
    assert client.post("/tokens/", {"name": "guion", "days": "1"}).status_code == 400
    client.post("/tokens/", {"revoke": str(token)})
    assert authenticate(secret) is None
    event = AuditEvent.objects.get(action="admin_token.revoke")
    assert event.actor == "console"
    # Los de otra persona no se pueden revocar.
    with acting(Actor.TERMINAL):
        theirs = create_token(User.objects.create_user("eva@example.com", PASSWORD), "suyo")
    assert client.post("/tokens/", {"revoke": str(theirs[0])}).status_code == 400
    assert authenticate(theirs[1].reveal()) is not None
