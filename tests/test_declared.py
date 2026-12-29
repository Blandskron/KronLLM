"""T1-14: ``kronllm apply`` y ``kronllm doctor`` (ADR-24; SECURITY.md, A-02 y A-25).

De la carpeta vacía a la respuesta, en ``test_server.py``. Los proveedores son simulados.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.db import OperationalError
from serving import CREDENTIAL, an_instance  # noqa: F401
from upstream import Reply, Upstream, error

from access.keys import create_key, revoke_key
from catalog.declared import Change, apply, read
from catalog.models import Alias, Credential, Provider
from catalog.services import open_credential, published, save_alias, save_provider
from config import cli
from core.secret import Secret
from core.settings import load
from installation import doctor
from tenancy.models import Organization

ROOT = Path(__file__).parent.parent
VALUE = "sk-Semilla-Que-No-Debe-Salir"
GOOD = """
[providers.openai]
kind = "openai"
credential_file = "clave"

[providers.propio]
kind = "openai-compatible"
base_url = "https://llm.example.com/v1/"

[aliases."gpt-4.1"]
provider = "openai"
model = "modelo-1"
"""
pytestmark = pytest.mark.django_db

type Order = Callable[..., tuple[int, str, str]]


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Order:
    monkeypatch.setattr("os.umask", lambda _: 0)

    def run(*arguments: Any) -> tuple[int, str, str]:
        code = cli.main([str(argument) for argument in arguments])
        output, notice = capsys.readouterr()
        for secret in (VALUE, CREDENTIAL):
            assert secret not in output + notice
        assert "Traceback" not in notice
        return code, output, notice

    return run


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Desde donde se ejecuta la orden, con una credencial y el archivo."""
    here = tmp_path / "proyecto"
    here.mkdir()
    (here / "clave").write_text(VALUE, encoding="utf-8")
    (here / "kronllm.toml").write_text(GOOD, encoding="utf-8")
    monkeypatch.chdir(here)
    return here


@pytest.fixture
def empty(mine: Organization) -> Organization:
    Alias.objects.in_organization(mine).delete()
    Provider.objects.in_organization(mine).delete()
    return mine


def rows(organization: Organization) -> list[Any]:
    kinds = (Provider, Credential, Alias)
    return [list(kind.objects.in_organization(organization).values()) for kind in kinds]


# --- Aplicar


def test_it_creates_what_the_file_says_and_repeating_changes_nothing(
    order: Order, folder: Path, empty: Organization
) -> None:
    code, output, notice = order("apply")

    assert (code, notice) == (0, "")
    assert output.splitlines() == [
        "proveedor openai: creado",
        "proveedor propio: creado",
        "alias gpt-4.1: creado",
    ]
    stored = rows(empty)
    openai, own = stored[0]
    assert (openai["base_url"], own["base_url"]) == (
        "https://api.openai.com/v1",
        "https://llm.example.com/v1",
    )

    code, output, _ = order("apply")
    assert (code, {line.partition(": ")[2] for line in output.splitlines()}) == (
        0,
        {"sin cambios"},
    )
    # Ni la credencial, que cifrada otra vez sería distinta, ni su fecha.
    assert rows(empty) == stored


def test_only_what_changed_is_said(order: Order, folder: Path, empty: Organization) -> None:
    order("apply")
    (folder / "clave").write_text("otra", encoding="utf-8")
    text = GOOD.replace("modelo-1", "modelo-2")
    (folder / "kronllm.toml").write_text(text, encoding="utf-8")

    assert order("apply")[1].splitlines() == [
        "proveedor openai: cambiado",
        "proveedor propio: sin cambios",
        "alias gpt-4.1: cambiado",
    ]
    provider = Provider.objects.in_organization(empty).get(name="openai")
    opened = open_credential(provider)
    assert opened is not None
    assert opened.reveal() == "otra"


def test_what_the_file_does_not_name_stays_and_is_said(
    order: Order, folder: Path, mine: Organization
) -> None:
    code, output, notice = order("apply")

    assert (code, "nube" in output) == (0, False)
    names = ["proveedor casa", "proveedor nube", "alias asistente", "alias local"]
    assert notice.splitlines() == [f"{name}: {Change.UNDECLARED}" for name in names]


def test_an_alias_can_use_a_provider_registered_before(folder: Path, mine: Organization) -> None:
    file = folder / "kronllm.toml"
    file.write_text('[aliases.x]\nprovider = "casa"\nmodel = "m"\n', encoding="utf-8")

    apply(mine, read(file))

    (destination,) = published(Alias.objects.in_organization(mine).get(name="x"))
    assert destination.provider.name == "casa"


def test_without_credential_file_the_stored_one_is_kept(
    order: Order, folder: Path, empty: Organization
) -> None:
    order("apply")
    (folder / "clave").unlink()
    assert "no se puede leer el archivo de la credencial" in order("apply")[2]

    text = GOOD.replace('credential_file = "clave"', "")
    (folder / "kronllm.toml").write_text(text, encoding="utf-8")
    assert "proveedor openai: sin cambios" in order("apply")[1]


def test_it_repairs_a_credential_that_does_not_open(folder: Path, empty: Organization) -> None:
    declaration = read(folder / "kronllm.toml")
    apply(empty, declaration)
    Credential.objects.in_organization(empty).update(sealed=f"k1.{'0' * 12}.{'A' * 40}")

    assert apply(empty, declaration)[0].change == Change.UPDATED
    provider = Provider.objects.in_organization(empty).get(name="openai")
    assert open_credential(provider) is not None


def test_an_alias_says_what_its_model_admits(
    order: Order, folder: Path, empty: Organization
) -> None:
    """T2-09: lo declarado se guarda, y cambiarlo es un cambio."""
    file = folder / "kronllm.toml"
    file.write_text(GOOD + "tools = false\ncontext_window = 128000\n", encoding="utf-8")

    order("apply")
    alias = Alias.objects.in_organization(empty).get(name="gpt-4.1")
    assert published(alias)[0].capabilities == {"tools": False, "context_window": 128000}
    assert "alias gpt-4.1: sin cambios" in order("apply")[1]

    file.write_text(GOOD + "tools = true\n", encoding="utf-8")
    assert "alias gpt-4.1: cambiado" in order("apply")[1]
    file.write_text(GOOD, encoding="utf-8")
    assert "alias gpt-4.1: cambiado" in order("apply")[1]
    assert published(Alias.objects.in_organization(empty).get(name="gpt-4.1"))[0].capabilities == {}


def test_an_alias_with_several_destinations_and_its_revisions(
    order: Order, folder: Path, empty: Organization
) -> None:
    """T3-01: en el archivo, y volver atrás desde la terminal."""
    several = GOOD.replace(
        'provider = "openai"\nmodel = "modelo-1"\n',
        "destinations = [\n"
        '  { provider = "propio", model = "m", tools = false },\n'
        '  { provider = "openai", model = "modelo-1", priority = 2, weight = 3 },\n'
        "]\n",
    )
    file = folder / "kronllm.toml"
    order("apply")
    file.write_text(several, encoding="utf-8")
    assert "alias gpt-4.1: cambiado" in order("apply")[1]
    assert "alias gpt-4.1: sin cambios" in order("apply")[1]

    code, output, _ = order("alias", "revisions", "gpt-4.1")
    assert (code, output.splitlines()) == (
        0,
        [
            "2 (en uso)",
            "  propio/m priority=1 weight=1",
            "  openai/modelo-1 priority=2 weight=3",
            "1",
            "  openai/modelo-1 priority=1 weight=1",
        ],
    )
    code, output, _ = order("alias", "use", "gpt-4.1", "1")
    assert (code, "usa la revisión 1" in output) == (0, True)
    (only,) = published(Alias.objects.in_organization(empty).get(name="gpt-4.1"))
    assert only.model == "modelo-1"
    code, _, notice = order("alias", "use", "gpt-4.1", "7")
    assert (code, "Tiene: 1, 2" in notice) == (1, True)
    # El archivo manda: aplicarlo publica lo que dice.
    assert "alias gpt-4.1: cambiado" in order("apply")[1]


def test_a_mistake_leaves_everything_as_it_was(
    order: Order, folder: Path, empty: Organization
) -> None:
    with (folder / "kronllm.toml").open("a", encoding="utf-8") as file:
        file.write('[aliases.malo]\nprovider = "nadie"\nmodel = "m"\n')

    code, output, notice = order("apply")

    assert (code, output) == (1, "")
    assert notice == "kronllm: [catalog] alias «malo»: no hay ningún proveedor con ese nombre\n"
    assert rows(empty) == [[], [], []]


PROVIDER = '[providers.x]\nkind = "openai-compatible"\nbase_url = "https://a.test/v1"\n'


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "[providers.nombre]"),
        ("[otra.x]\na = 1", "[providers.nombre]"),
        (
            f'{PROVIDER}api_key = "{VALUE}"',
            "proveedor «x»: solo admite base_url, boundary, credential_file",
        ),
        (f'{PROVIDER}"{VALUE}" = 1', "La credencial no se escribe aquí"),
        (f'{PROVIDER}credential_file = "{VALUE}"', "proveedor «x»: no se puede leer"),
        (f"[providers.x]\nkind = {VALUE}", "línea 2, columna 8"),
        (f'[providers.x]\nkind = "C:\\{VALUE}"', "línea 2"),
        (f"{PROVIDER}{PROVIDER}", "línea 4"),
        ('[providers.x]\nbase_url = "https://a.test/v1"', "falta kind"),
        (f'[providers.x]\nkind = "{VALUE}"', "debe ser uno de: openai, groq"),
        ('[providers.x]\nkind = "openai"', "necesita credencial"),
        ("[providers.x]\nkind = 1", "kind debe ser un texto"),
        ('[providers.x]\nkind = ""', "kind debe ser un texto"),
        (f'[providers."{VALUE}"]\nkind = "openai"', "proveedor número 1: "),
        ('[providers]\nkind = "openai"', "como [providers.nombre]"),
        ("providers = 1", "como [providers.nombre]"),
        ('[aliases.x]\nmodel = "m"', "alias «x»: falta provider"),
        ('[aliases.gpt-4.1]\nprovider = "x"\nmodel = "m"', 'comillas, como [aliases."a.b"]'),
        (f'{PROVIDER}[aliases.x]\nprovider = "x"\nmodel = "{VALUE} "', "sin espacios"),
        (PROVIDER.replace("https", "http"), "KRONLLM_PRIVATE_PROVIDERS"),
        (PROVIDER.replace("a.test", f"u:{VALUE}@a.test"), "ni contraseña"),
        (
            f'{PROVIDER}[aliases.x]\nprovider = "x"\nmodel = "m"\ntools = "no"',
            "alias «x»: tools es",
        ),
        (f'{PROVIDER}[aliases.x]\nprovider = "x"\nmodel = "m"\ncontext_window = 0', "mayor que"),
        (f'{PROVIDER}[aliases.x]\ndestinations = "x"', "es una lista de destinos"),
        (f'{PROVIDER}[aliases.x]\nprovider = "x"\nmodel = "m"\nallow_external = 1', "true o false"),
        (f'{PROVIDER}[aliases.x]\ndestinations = [{{ provider = "x" }}]', "provider y model son"),
    ],
)
def test_a_wrong_file_is_explained_without_repeating_it(
    order: Order, folder: Path, empty: Organization, content: str, message: str
) -> None:
    (folder / "kronllm.toml").write_text(content, encoding="utf-8")

    code, output, notice = order("apply")

    assert (code, output) == (1, "")
    assert message in notice
    assert rows(empty) == [[], [], []]


def test_a_file_that_cannot_be_read(order: Order, folder: Path, empty: Organization) -> None:
    file = folder / "kronllm.toml"
    file.write_bytes(GOOD.encode("utf-16"))
    assert "UTF-8" in order("apply")[2]
    file.write_bytes(b"\xef\xbb\xbf" + GOOD.replace("\n", "\r\n").encode())
    assert order("apply")[0] == 0
    file.unlink()
    assert "--file" in order("apply")[2]
    assert order("apply", "--file", folder / VALUE)[0] == 1


def test_the_example_of_the_manual_is_valid(tmp_path: Path) -> None:
    manual = (ROOT / "docs/integrar.md").read_text(encoding="utf-8")
    examples = re.findall(r"^```toml\n(.+?)^```", manual, re.MULTILINE | re.DOTALL)
    assert examples
    for example in examples:
        file = tmp_path / "kronllm.toml"
        file.write_text(example, encoding="utf-8")
        declaration = read(file)
        assert declaration.providers
        assert declaration.aliases


# --- Diagnosticar


def listing(*models: str) -> Reply:
    return Reply(body=json.dumps({"data": [{"id": model} for model in models]}).encode())


def diagnosis(order: Order) -> tuple[int, dict[tuple[str, str | None], str]]:
    """El código de salida y, de cada cosa mirada, su resultado."""
    code, output, notice = order("doctor", "--json")
    assert notice == ""
    found = json.loads(output)
    assert found["ok"] == (code == 0)
    for check in found["checks"]:
        assert check.keys() == {"check", "status", "code", "detail", "fix", "name"}
        assert (check["status"] == "ok") == (check["fix"] is None) == (check["code"] == "ok")
    return code, {(check["check"], check["name"]): check["code"] for check in found["checks"]}


def test_a_ready_instance_passes(order: Order, mine: Organization, upstream: Upstream) -> None:
    create_key(mine, "app")
    # Ollama nombra con etiqueta lo que se pide sin ella.
    upstream.reply(listing("llama:latest"), listing("modelo-real"))

    assert diagnosis(order) == (
        0,
        {
            ("database", None): "ok",
            ("master_key", None): "ok",
            ("provider", "casa"): "ok",
            ("provider", "nube"): "ok",
            ("alias", "asistente"): "ok",
            ("alias", "local"): "ok",
            ("key", None): "ok",
        },
    )
    assert {request.path for request in upstream.requests} == {"/v1/models"}


def test_it_tells_what_fails(order: Order, mine: Organization, upstream: Upstream) -> None:
    row, _ = create_key(mine, "app")
    revoke_key(mine, row.identifier)
    save_provider(mine, "zeta", "ollama", base_url=f"{upstream.url}/v1")
    save_alias(mine, "otro", provider="zeta", model="m")
    detail = Reply(401, body=f"{VALUE} {CREDENTIAL}".encode())
    upstream.reply(detail, listing(VALUE), error(503))

    code, found = diagnosis(order)

    assert code == 1
    assert list(found.values()) == [
        *("ok", "ok", "credential", "ok", "unavailable"),
        *("model_not_listed", "not_checked", "not_checked", "none"),
    ]

    upstream.reply(detail, listing(VALUE), error(503))
    code, output, _ = order("doctor")
    assert code == 1
    assert "falla  provider casa: rechaza la credencial" in output
    assert "       Arreglo: pon una credencial válida" in output
    assert "aviso  alias asistente: «nube» no incluye ese modelo" in output


def test_a_warning_does_not_fail(order: Order, mine: Organization, upstream: Upstream) -> None:
    create_key(mine, "app")
    upstream.always(listing())

    code, found = diagnosis(order)

    assert (code, found["alias", "local"]) == (0, "model_not_listed")


def test_what_cannot_be_listed_is_not_checked(
    order: Order, mine: Organization, upstream: Upstream
) -> None:
    create_key(mine, "app")
    url, secret = f"{upstream.url}/openai/v1", Secret(CREDENTIAL)
    save_provider(mine, "azul", "azure-openai", base_url=url, credential=secret)
    save_alias(mine, "despliegue", provider="azul", model="mi-despliegue")
    upstream.always(listing("gpt-4.1"))

    code, found = diagnosis(order)

    assert (code, found["alias", "despliegue"]) == (0, "not_checked")


def test_each_destination_is_checked(order: Order, mine: Organization, upstream: Upstream) -> None:
    """T3-01: basta un destino que su proveedor no lista para avisar."""
    create_key(mine, "app")
    destinations = [
        {"provider": "nube", "model": "uno"},
        {"provider": "casa", "model": "dos", "priority": 2},
    ]
    save_alias(mine, "doble", destinations=destinations)
    upstream.always(listing("uno", "dos"))
    assert diagnosis(order)[1]["alias", "doble"] == "ok"

    upstream.always(listing("uno"))
    _, output, _ = order("doctor")
    assert "aviso  alias doble: «casa» no incluye ese modelo" in output


def test_a_credential_that_does_not_open(
    order: Order, mine: Organization, upstream: Upstream
) -> None:
    Credential.objects.in_organization(mine).update(sealed=f"k1.{'0' * 12}.{'A' * 40}")

    code, found = diagnosis(order)

    assert (code, found["provider", "nube"]) == (1, "credential_unreadable")
    assert upstream.requests == []


def test_an_instance_without_its_key(order: Order, mine: Organization, settings: Any) -> None:
    file = settings.KRONLLM.master_key_file
    file.write_bytes(VALUE.encode())
    assert diagnosis(order) == (1, {("database", None): "ok", ("master_key", None): "invalid"})

    file.unlink()
    assert diagnosis(order)[1]["master_key", None] == "missing"
    # Con credenciales guardadas, «migrate» no la repone: no se propone.
    assert "de tu copia y ponla" in order("doctor")[1]
    Credential.objects.in_organization(mine).delete()
    assert "Arreglo: ejecuta «kronllm migrate»" in order("doctor")[1]


def test_a_new_instance_says_the_next_step(
    order: Order, empty: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, found = diagnosis(order)
    assert (code, found["alias", None], found["key", None]) == (1, "none", "none")

    monkeypatch.setattr(doctor, "is_migrated", lambda: False)
    assert diagnosis(order) == (1, {("database", None): "not_migrated"})


def test_a_database_that_does_not_answer(
    order: Order, mine: Organization, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down() -> bool:
        raise OperationalError(VALUE)

    monkeypatch.setattr(doctor, "is_migrated", down)
    assert diagnosis(order) == (1, {("database", None): "unreachable"})
    assert "KRONLLM_DATA_DIR" in order("doctor")[1]

    folder = str(settings.KRONLLM.data_dir)
    url = f"postgresql://u:{VALUE}@db/x"
    settings.KRONLLM = load({"KRONLLM_DATA_DIR": folder, "KRONLLM_DATABASE_URL": url})
    assert "KRONLLM_DATABASE_URL" in order("doctor")[1]


def test_a_wrong_configuration_is_told_the_same_way(tmp_path: Path) -> None:
    """Django no llega a arrancar: hace falta otro proceso."""
    program = "import sys; from config.cli import main; sys.exit(main())"
    clean = {name: value for name, value in os.environ.items() if name[:8] != "KRONLLM_"}
    clean |= {"DJANGO_SETTINGS_MODULE": "config.settings"}

    def run(**environment: str) -> Any:
        done = subprocess.run(
            [sys.executable, "-c", program, "doctor", "--json"],
            capture_output=True,
            encoding="utf-8",
            env=clean | environment,
            cwd=ROOT,
        )
        assert (done.returncode, done.stderr) == (1, "")
        assert VALUE not in done.stdout
        [check] = json.loads(done.stdout)["checks"]
        return check["check"], check["code"]

    assert run() == ("configuration", "invalid")
    (tmp_path / "master.key").write_text(VALUE, encoding="utf-8")
    if os.name == "posix":
        (tmp_path / "master.key").chmod(0o600)
    assert run(KRONLLM_DATA_DIR=str(tmp_path)) == ("master_key", "invalid")
    assert run(KRONLLM_DATA_DIR=str(tmp_path / "nada")) == ("database", "unreachable")


def test_the_boundary_is_declared_and_external_unless_said(
    order: Order, folder: Path, empty: Organization
) -> None:
    """T2-01: «local» lo declara quien administra; sin decirlo, sale (ADR-10)."""
    (folder / "kronllm.toml").write_text(
        GOOD.replace('base_url = "https://', 'boundary = "local"\nbase_url = "https://'),
        encoding="utf-8",
    )

    assert order("apply")[0] == 0

    found = dict(Provider.objects.in_organization(empty).values_list("name", "boundary"))
    assert found == {"openai": "external", "propio": "local"}
    (folder / "kronllm.toml").write_text(
        GOOD.replace('"openai"\ncred', '"openai"\nboundary = "fuera"\ncred'), encoding="utf-8"
    )
    code, _, notice = order("apply")
    assert (code, "«local» o «external»" in notice) == (1, True)
