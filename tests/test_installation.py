"""T1-03: nace un propietario y solo uno (SECURITY.md, A-13)."""

import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from simultaneous import simultaneous
from terminal import start

from access.limits import Limit, TooManyAttempts
from access.models import AttemptCounter, User
from access.services import NewUser
from config import cli
from core.master_key import MasterKeyMissing
from core.net import probe
from core.settings import load
from installation import services
from installation.models import Installation
from installation.services import (
    CODE_LIMIT,
    AlreadyInstalled,
    InvalidCode,
    install_from_terminal,
    install_with_code,
    is_installed,
    issue_code,
    prepare,
)

ROOT = Path(__file__).parent.parent
PASSWORD = "caballo-grapa-bateria"
OWNER = NewUser("ana@example.com", PASSWORD, "Ana")
pytestmark = pytest.mark.django_db


def wrong(code: str = "0000") -> None:
    with pytest.raises(InvalidCode):
        install_with_code(code, OWNER)


# --- Código


def test_the_code_creates_the_owner_once() -> None:
    code, _ = issue_code()

    owner = install_with_code(code, OWNER)

    assert (owner.is_owner, owner.is_active, owner.email) == (True, True, "ana@example.com")
    assert is_installed()
    wrong(code)  # y no dice que ese correo ya existe
    with pytest.raises(AlreadyInstalled):
        issue_code()
    with pytest.raises(AlreadyInstalled):
        install_from_terminal(OWNER)
    assert User.objects.count() == 1


def test_a_code_is_long_and_is_not_stored() -> None:
    code, _ = issue_code()
    row = Installation.objects.get()

    assert re.fullmatch(r"([0-9A-HJKMNP-TV-Z]{4}-){6}[0-9A-HJKMNP-TV-Z]{4}", code)
    assert code != issue_code()[0]
    assert code.replace("-", "") not in str(vars(row))


def test_the_code_admits_how_people_write(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "CODE_ALPHABET", "01")
    code, _ = issue_code()

    written = code.lower().replace("0", "o").replace("1", "l").replace("-", " ")
    install_with_code(f" {written} ", OWNER)


def test_an_expired_or_replaced_code_is_wrong() -> None:
    first, _ = issue_code()
    second, _ = issue_code()
    wrong(first)

    Installation.objects.update(code_expires_at=timezone.now())
    wrong(second)
    assert not is_installed()


@pytest.mark.parametrize("code", ["", "-", "0" * 28])
def test_without_an_issued_code_nothing_opens(code: str) -> None:
    wrong(code)
    assert User.objects.count() == 0


def test_guessing_runs_out_until_the_terminal_gives_another() -> None:
    code, _ = issue_code()
    for _ in range(CODE_LIMIT.attempts):
        wrong()

    with pytest.raises(TooManyAttempts):
        install_with_code(code, OWNER)
    install_with_code(issue_code()[0], OWNER)


def test_a_weak_password_does_not_spend_attempts() -> None:
    code, _ = issue_code()

    with pytest.raises(ValidationError):
        install_with_code(code, NewUser("ana@example.com", "corta"))

    assert not AttemptCounter.objects.exists()
    install_with_code(code, OWNER)


def test_a_failure_halfway_leaves_everything_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    code, _ = issue_code()

    def broken(_: NewUser) -> User:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(services, "create_owner", broken)
        with pytest.raises(RuntimeError):
            install_with_code(code, OWNER)

    assert not is_installed()
    install_with_code(code, OWNER)


def through_browser() -> Callable[[int], User]:
    code, _ = issue_code()
    return lambda n: install_with_code(code, NewUser(f"p{n}@example.com", PASSWORD))


def through_terminal() -> Callable[[int], User]:
    return lambda n: install_from_terminal(NewUser(f"p{n}@example.com", PASSWORD))


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.parametrize("way", [through_browser, through_terminal])
def test_twenty_at_once_create_one(
    way: Callable[[], Callable[[int], User]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Que decida la base, no el límite de intentos.
    many = Limit(CODE_LIMIT.name, 100, CODE_LIMIT.window)
    monkeypatch.setattr(services, "CODE_LIMIT", many)

    results = simultaneous(20, way())

    owners = [result for result in results if isinstance(result, User)]
    assert list(User.objects.all()) == owners
    assert len(owners) == 1
    losers = [result for result in results if not isinstance(result, User)]
    assert {type(loser) for loser in losers} <= {AlreadyInstalled, InvalidCode}


def test_the_database_itself_enforces_the_rules() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Installation.objects.create(id=2)
    with pytest.raises(IntegrityError), transaction.atomic():
        Installation.objects.update(completed_at=timezone.now(), code_hash="a")


# --- Clave maestra


@pytest.fixture
def folder(tmp_path: Path, settings: Any) -> Path:
    settings.KRONLLM = load({"KRONLLM_DATA_DIR": str(tmp_path)})
    return tmp_path


def test_the_first_time_creates_the_key(folder: Path) -> None:
    prepare()
    first = (folder / "master.key").read_bytes()
    prepare()

    assert (folder / "master.key").read_bytes() == first


def test_a_lost_key_is_never_replaced(folder: Path) -> None:
    prepare()
    install_from_terminal(OWNER)
    (folder / "master.key").unlink()

    with pytest.raises(MasterKeyMissing):
        prepare()
    assert not (folder / "master.key").exists()


def test_without_key_there_is_no_owner(folder: Path) -> None:
    with pytest.raises(MasterKeyMissing):
        install_from_terminal(OWNER)
    assert not is_installed()


def test_an_external_key_is_not_created(tmp_path: Path, settings: Any) -> None:
    key = tmp_path / "montada"
    environment = {"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_MASTER_KEY_FILE": str(key)}
    settings.KRONLLM = load(environment)

    with pytest.raises(MasterKeyMissing):
        prepare()
    assert not key.exists()


# --- Terminal


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    file = tmp_path / "clave"
    file.write_text(f"{PASSWORD}\n", encoding="utf-8")
    return file


@pytest.fixture
def order(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[..., tuple[int, str, str]]:
    monkeypatch.setattr(os, "umask", lambda _: 0)

    def run(*arguments: Any) -> tuple[int, str, str]:
        code = cli.main([str(argument) for argument in arguments])
        return code, *capsys.readouterr()

    return run


def test_recovering_without_email_needs_only_one_owner(
    order: Callable[..., tuple[int, str, str]], secret: Path
) -> None:
    recover = ("recover-owner", "--password-file", secret)
    assert "todavía no hay propietario" in order(*recover)[2]
    install_from_terminal(OWNER)
    assert order(*recover)[:2] == (
        0,
        "Contraseña cambiada y sesiones cerradas: ana@example.com\n",
    )

    User.objects.create_user("eva@example.com", PASSWORD, is_owner=True)
    code, _, error = order(*recover)
    assert (code, "ana@example.com, eva@example.com" in error) == (1, True)
    assert order(*recover, "--email", "eva@example.com")[0] == 0
    assert order(*recover, "--email", "nadie@example.com")[0] == 1


def test_a_password_is_asked_twice_and_never_an_argument(
    order: Callable[..., tuple[int, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    create = ("create-owner", "--email", "ana@example.com")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert "--password-file" in order(*create)[2]

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    typed = iter([PASSWORD, "otra", PASSWORD, PASSWORD])
    monkeypatch.setattr("getpass.getpass", lambda _: next(typed))
    assert "no coinciden" in order(*create)[2]
    assert order(*create)[0] == 0
    assert order(*create) == (
        1,
        "",
        "kronllm: [installation] esta instancia ya tiene propietario\n",
    )
    with pytest.raises(SystemExit):
        order(*create, "--password", PASSWORD)


@pytest.mark.parametrize("content", [b"corta", b"\xff\xfe"])
def test_a_wrong_password_file_says_why(
    order: Callable[..., tuple[int, str, str]], tmp_path: Path, content: bytes
) -> None:
    file = tmp_path / "x"
    file.write_bytes(content)

    code, _, error = order("create-owner", "--email", "a@example.com", "--password-file", file)

    assert (code, error.startswith("kronllm: "), "Traceback" in error) == (1, True, False)


def test_from_an_empty_folder_to_an_owner(tmp_path: Path, secret: Path) -> None:
    """Procesos de verdad, sin nada preparado: lo que hace quien instala."""
    data = tmp_path / "datos"
    data.mkdir()
    environment = {name: value for name, value in os.environ.items() if name[:7] != "KRONLLM"}
    environment.pop("DJANGO_SETTINGS_MODULE", None)
    environment |= {"KRONLLM_DATA_DIR": str(data), "PYTHONUTF8": "1"}

    def run(*arguments: str) -> tuple[int, str, str]:
        program = [
            sys.executable,
            "-c",
            "import sys; from config.cli import main; sys.exit(main())",
        ]
        done = subprocess.run(
            [*program, *arguments], capture_output=True, encoding="utf-8", env=environment, cwd=ROOT
        )
        assert PASSWORD not in done.stdout + done.stderr
        return done.returncode, done.stdout, done.stderr

    code, _, error = run("setup-code")
    assert (code, "kronllm migrate" in error) == (1, True)

    code, output, _ = run("migrate")
    assert (code, "kronllm setup-code" in output) == (0, True)
    if os.name == "posix":
        assert all(file.stat().st_mode & 0o077 == 0 for file in data.iterdir())
    code, output, error = run("setup-code")
    assert (code, len(output.strip()), "30 minutos" in error) == (0, 34, True)
    create = ("create-owner", "--email", "ana@example.com", "--password-file", str(secret))
    assert run(*create) == (0, "Propietario creado: ana@example.com\n", "")

    (data / "master.key").unlink()
    code, _, error = run("migrate")
    assert (code, "recupérala de tu copia" in error) == (1, True)


def test_serve_can_prepare_the_base_itself(tmp_path: Path) -> None:
    """Lo que hace el Compose: arrancar en una carpeta vacía, sin «kronllm migrate» antes."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    server = start(tmp_path, "serve", "--migrate", "--port", str(port))
    try:
        deadline = time.monotonic() + 60
        while probe(port) != 200:
            assert server.poll() is None, server.communicate()
            assert time.monotonic() < deadline
            time.sleep(0.2)
        assert (tmp_path / "master.key").exists()
    finally:
        server.terminate()
        output, error = server.communicate(timeout=30)
    # La salida estándar es la del registro: preparar la base no escribe en ella.
    assert output == ""
    assert "Traceback" not in error
