"""T2-10: la consola. Proveedores, alias, claves y consumo sin terminal, con permisos y sin
enseñar secretos."""

import hashlib
import re
from typing import Any

import pytest
from django.test import Client

from access.members import TERMINAL, grant
from access.models import ApiKey, User
from access.services import NewUser
from audit.models import AuditEvent
from catalog.models import Provider
from catalog.services import open_credential, save_provider
from config.server import compose, is_data
from console import assets
from core.secret import Secret
from installation.services import install_from_terminal, issue_code
from tenancy.services import default_organization

pytestmark = [pytest.mark.django_db, pytest.mark.urls("console.urls")]
PASSWORD = "caballo-grapa-bateria"
CREDENTIAL = "sk-credencial-de-la-consola"


@pytest.fixture
def owner() -> User:
    return install_from_terminal(NewUser("ana@example.com", PASSWORD, "Ana"))


def entered(client: Client, email: str = "ana@example.com") -> Client:
    answer = client.post("/login/", {"email": email, "password": PASSWORD})
    assert answer.status_code == 302, answer.content
    return client


def text(answer: Any) -> str:
    return str(answer.content.decode())


def test_before_installing_it_asks_for_the_code(client: Client) -> None:
    assert client.get("/login/")["Location"] == "/setup/"
    code, _ = issue_code()
    page = client.post("/setup/", {"code": "mal", "email": "ana@example.com", "password": PASSWORD})
    assert page.status_code == 400
    assert "El código no vale" in text(page)
    short = client.post("/setup/", {"code": code, "email": "ana@example.com", "password": "corta"})
    assert short.status_code == 400
    done = client.post("/setup/", {"code": code, "email": "ana@example.com", "password": PASSWORD})
    assert done["Location"] == "/"
    assert User.objects.get().is_owner
    assert client.get("/").status_code == 200
    assert client.get("/setup/").status_code == 404


def test_every_page_needs_a_session(client: Client, owner: User) -> None:
    for path in ("/", "/providers/", "/aliases/", "/keys/", "/usage/"):
        assert client.get(path)["Location"].startswith("/login/")
    wrong = client.post("/login/", {"email": "ana@example.com", "password": "no-es-esta-clave"})
    assert wrong.status_code == 401
    assert "no son correctos" in text(wrong)


def test_the_first_response_without_a_terminal(client: Client, owner: User) -> None:
    entered(client)
    saved = client.post(
        "/providers/",
        {
            "name": "nube",
            "kind": "openai-compatible",
            "base_url": "https://llm.example.com/v1",
            "boundary": "external",
            "credential": CREDENTIAL,
        },
    )
    assert saved.status_code == 200
    assert CREDENTIAL not in text(saved)
    provider = Provider.objects.in_organization(default_organization()).get(name="nube")
    found = open_credential(provider)
    assert found is not None
    assert found.reveal() == CREDENTIAL

    alias = client.post("/aliases/", {"name": "asistente", "provider": "nube", "model": "m-1"})
    assert alias.status_code == 200
    assert "nube/m-1" in text(alias)

    created = client.post("/keys/", {"name": "mi-app"})
    key = re.search(r"kllm_[0-9a-z]+_[0-9A-Za-z]+", text(created))
    assert key is not None
    listed = text(client.get("/keys/"))
    assert key[0] not in listed
    assert "mi-app" in listed

    home = text(client.get("/"))
    assert "Tienes 1." in home
    assert "http://testserver/v1/chat/completions" in home

    events = AuditEvent.objects.filter(actor="console").order_by("id")
    actions = {event.action for event in events}
    assert {"provider.create", "credential.set", "alias.create", "api_key.create"} <= actions
    assert all(event.details["by"] == str(owner.pk) for event in events)


def test_an_error_keeps_what_was_written_but_not_the_credential(
    client: Client, owner: User
) -> None:
    entered(client)
    answer = client.post(
        "/providers/", {"name": "nube", "kind": "openai-compatible", "credential": CREDENTIAL}
    )
    assert answer.status_code == 400
    assert "necesita su dirección" in text(answer)
    assert 'value="nube"' in text(answer)
    assert CREDENTIAL not in text(answer)


def test_a_key_is_revoked_from_its_row(client: Client, owner: User) -> None:
    entered(client)
    client.post("/keys/", {"name": "mi-app"})
    row = ApiKey.objects.across_organizations().get()
    answer = client.post("/keys/", {"revoke": str(row)})
    assert "Revocada" in text(answer)
    row.refresh_from_db()
    assert row.revoked_at is not None


def test_a_viewer_sees_but_does_not_change(client: Client, owner: User) -> None:
    organization = default_organization()
    save_provider(organization, "nube", "openai", credential=Secret(CREDENTIAL))
    User.objects.create_user("vera@example.com", PASSWORD)
    grant(TERMINAL, organization, "vera@example.com", "viewer")
    entered(client, "vera@example.com")
    page = text(client.get("/providers/"))
    assert "nube" in page
    assert 'name="credential"' not in page
    assert client.post("/keys/", {"name": "x"}).status_code == 403
    assert client.post("/providers/", {"name": "y", "kind": "openai"}).status_code == 403
    assert not ApiKey.objects.across_organizations().exists()


def test_without_a_membership_there_is_nothing(client: Client, owner: User) -> None:
    User.objects.create_user("nadie@example.com", PASSWORD)
    entered(client, "nadie@example.com")
    assert client.get("/").status_code == 403


def test_the_usage_page(client: Client, owner: User) -> None:
    entered(client)
    page = client.get("/usage/")
    assert page.status_code == 200
    assert "Ninguna petición" in text(page)


def test_headers_close_the_page(client: Client, owner: User) -> None:
    answer = client.get("/login/")
    policy = answer["Content-Security-Policy"]
    assert "default-src 'none'" in policy
    assert "script-src" not in policy
    assert answer["X-Frame-Options"] == "DENY"
    assert answer["Cache-Control"] == "no-store"
    assert '<html lang="es" class="kron" data-theme="system"' in text(answer)
    assert "<script" not in text(entered(client).get("/"))


def test_kronds_is_the_copied_version(client: Client) -> None:
    for path, asset in assets.ASSETS.items():
        answer = client.get(f"/kds/0.2.1/{path}")
        assert answer.status_code == 200
        assert answer["Content-Type"] == asset.content_type
        assert hashlib.sha256(answer.content).hexdigest() == asset.sha256
        assert "immutable" in answer["Cache-Control"]
    for path in ("../views.py", "LICENSE", "kron.css", "assets/../core.css"):
        assert client.get(f"/kds/0.2.1/{path}").status_code == 404


def test_the_console_answers_the_probes_alone(client: Client) -> None:
    assert client.get("/health/live").json() == {"ok": True}
    assert client.get("/health/ready").status_code in {200, 503}


async def _call(app: Any, path: str) -> list[str]:
    seen: list[str] = []

    async def plane(name: str, scope: Any) -> None:
        seen.append(name)

    async def data(scope: Any, receive: Any, send: Any) -> None:
        await plane("data", scope)

    async def console(scope: Any, receive: Any, send: Any) -> None:
        await plane("console", scope)

    await compose(data, console)({"type": "http", "path": path}, None, None)
    await compose(data, None)({"type": "http", "path": path}, None, None)
    await compose(None, console)({"type": "http", "path": path}, None, None)
    return seen


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/v1/chat/completions", ["data", "data", "console"]),
        ("/v1", ["data", "data", "console"]),
        ("/health/ready", ["data", "data", "console"]),
        ("/metrics", ["data", "data", "console"]),
        ("/", ["console", "data", "console"]),
        ("/v1x", ["console", "data", "console"]),
        ("/login/", ["console", "data", "console"]),
    ],
)
def test_each_plane_gets_its_paths(path: str, expected: list[str]) -> None:
    import asyncio

    assert asyncio.run(_call(None, path)) == expected
    assert is_data(path) == (expected[0] == "data")
