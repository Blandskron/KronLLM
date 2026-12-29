"""T4-07: mínimos de la organización que un proyecto solo puede endurecer (SECURITY.md, A-21)."""

from collections.abc import Callable

import pytest
from serving import Client, Serve, a_server, an_instance  # noqa: F401
from upstream import Upstream, chat

from access.keys import create_key
from access.policy import Rules, clear_policy, rules, set_policy
from access.services import AccessError
from catalog.services import save_provider
from config import cli
from tenancy.models import Organization
from tenancy.services import create_project

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def test_two_rules_together_only_get_harder() -> None:
    org = Rules(frozenset({"a/1", "b/2"}), local_only=False, max_output_tokens=1000)
    project = Rules(frozenset({"b/2", "c/3"}), local_only=True, max_output_tokens=None)

    assert org.harder(project) == Rules(frozenset({"b/2"}), True, 1000)
    assert Rules().harder(org) == org
    assert org.harder(Rules()) == org


def test_a_project_inherits_and_cannot_loosen(mine: Organization) -> None:
    web = create_project(mine, "web")
    set_policy(mine, allowed=["nube/modelo-real", "casa/llama"], max_output_tokens=500)

    set_policy(mine, project=web, allowed=["casa/llama"], local_only=True)
    assert rules(mine, web) == Rules(frozenset({"casa/llama"}), True, 500)
    assert rules(mine) == Rules(frozenset({"nube/modelo-real", "casa/llama"}), False, 500)
    with pytest.raises(AccessError, match="modelos que permita la organización"):
        set_policy(mine, project=web, allowed=["otro/x"])
    with pytest.raises(AccessError, match="a menos"):
        set_policy(mine, project=web, max_output_tokens=501)
    clear_policy(mine, web)
    assert rules(mine, web) == rules(mine)


@pytest.mark.parametrize(
    ("options", "text"),
    [
        ({"allowed": []}, "al menos uno"),
        ({"allowed": ["sin-barra"]}, "proveedor/modelo"),
        ({"max_output_tokens": 0}, "salida máxima"),
    ],
)
def test_a_wrong_rule_is_explained(
    mine: Organization, options: dict[str, object], text: str
) -> None:
    with pytest.raises(AccessError, match=text):
        set_policy(mine, **options)  # type: ignore[arg-type]


def test_only_allowed_destinations_are_listed_or_used(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    set_policy(mine, allowed=["casa/llama"])
    upstream.always(chat())
    client = serve()

    names = [model["id"] for model in client.send("GET", "/v1/models").json()["data"]]
    assert names == ["local"]
    assert client.ask("asistente").status == 404
    assert client.ask("local").status == 200


def test_a_project_can_ask_for_local_only(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    web = create_project(mine, "web")
    save_provider(mine, "casa", "ollama", base_url=f"{upstream.url}/v1", boundary="local")
    set_policy(mine, project=web, local_only=True)
    upstream.always(chat())
    client = serve()
    _, key = create_key(mine, "web", project=web)
    inside = Client(client.port, key.reveal())

    assert client.ask("asistente").status == 200
    assert inside.ask("asistente").status == 404
    assert inside.ask("local").status == 200


def test_the_output_cap_fills_in_or_refuses(
    serve: Serve, mine: Organization, upstream: Upstream
) -> None:
    set_policy(mine, max_output_tokens=50)
    upstream.always(chat())
    client = serve()

    assert client.ask().status == 200
    assert upstream.requests[-1].json()["max_completion_tokens"] == 50
    assert client.ask(max_tokens=20).status == 200
    refused = client.ask(max_tokens=51)
    assert (refused.status, refused.error["code"]) == (400, "output_limit_exceeded")


type Order = Callable[..., tuple[int, str, str]]


def test_from_the_terminal(
    mine: Organization, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("os.umask", lambda _: 0)
    create_project(mine, "web")
    arguments = ["policy", "set", "--model", "casa/llama", "--max-output", "100"]
    assert cli.main(arguments) == 0
    assert capsys.readouterr().out == "modelos: casa/llama\nsolo local: no\nsalida máxima: 100\n"
    assert cli.main(["policy", "set", "--project", "web", "--local"]) == 0
    assert "solo local: sí" in capsys.readouterr().out
    assert cli.main(["policy", "set", "--project", "web", "--model", "nube/x"]) == 1
    assert "[access]" in capsys.readouterr().err
