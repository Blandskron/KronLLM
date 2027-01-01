"""T1-11: una copia vuelve solo con su clave maestra, y si no vuelve entera no deja nada (A-01)."""

import base64
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from terminal import kronllm

from core import master_key
from core.secret import Secret
from core.settings import PostgreSQL
from installation.backup import backup, restore
from installation.services import InstallationError

CREDENTIAL = "sk-credencial-de-la-copia"
PASSWORD = "caballo-grapa-bateria"
DECLARED = """
[providers.nube]
kind = "openai-compatible"
base_url = "https://llm.example.com/v1"
credential_file = "credencial"

[aliases.asistente]
provider = "nube"
model = "modelo-real"
"""


def ok(data: Path, *arguments: str | Path) -> tuple[str, str]:
    code, output, error = kronllm(data, *arguments)
    assert code == 0, error
    return output, error


def refused(data: Path, *arguments: str | Path) -> str:
    code, output, error = kronllm(data, *arguments)
    assert (code, output, error.startswith("kronllm: ")) == (1, "", True), error
    assert "Traceback" not in error
    return error


@pytest.fixture
def installed(tmp_path: Path) -> Path:
    """Una instancia con propietario, un proveedor con su credencial y una clave de API."""
    data = tmp_path / "antes"
    data.mkdir()
    (tmp_path / "credencial").write_text(CREDENTIAL, encoding="utf-8")
    (tmp_path / "kronllm.toml").write_text(DECLARED, encoding="utf-8")
    (tmp_path / "secreto").write_text(PASSWORD, encoding="utf-8")
    ok(data, "migrate")
    ok(data, "create-owner", "--email", "ana@example.com", "--password-file", tmp_path / "secreto")
    ok(data, "apply", "--file", tmp_path / "kronllm.toml")
    ok(data, "keys", "create", "app")
    return data


@pytest.fixture
def copy(installed: Path) -> Path:
    destination = installed.parent / "copia.sqlite3"
    ok(installed, "backup", destination)
    return destination


def empty(tmp_path: Path, name: str = "despues") -> Path:
    data = tmp_path / name
    data.mkdir()
    return data


def test_the_copy_does_not_carry_the_key(installed: Path) -> None:
    destination = installed.parent / "copia.sqlite3"
    keyring = master_key.read(installed / "master.key")

    output, error = ok(installed, "backup", destination)

    assert output == f"Copia hecha en {destination}.\n"
    assert (keyring.current.id in error, "aparte" in error) == (True, True)
    content = destination.read_bytes()
    for secret in (CREDENTIAL, base64.b64encode(keyring.current.value.reveal()).decode()):
        assert secret.encode() not in content
    if os.name == "posix":
        assert destination.stat().st_mode & 0o077 == 0
    assert [file.name for file in installed.parent.iterdir() if file.name.startswith(".")] == []


def test_a_copy_comes_back_with_its_key_and_only_with_it(tmp_path: Path, copy: Path) -> None:
    data = empty(tmp_path)

    assert "falta la clave maestra" in refused(data, "restore", copy)
    assert list(data.iterdir()) == []

    other = empty(tmp_path, "otra")
    ok(other, "migrate")
    error = refused(data, "restore", copy, "--key", other / "master.key")
    assert "no abre las credenciales de nube" in error
    assert list(data.iterdir()) == []  # ni la base ni la clave que había puesto

    output, _ = ok(data, "restore", copy, "--key", tmp_path / "antes" / "master.key")

    assert output.startswith("Copia restaurada")
    assert "  app  " in ok(data, "keys", "list")[0]
    assert "ya tiene propietario" in refused(
        data, "create-owner", "--email", "otro@example.com", "--password-file", tmp_path / "secreto"
    )
    if os.name == "posix":
        assert all(file.stat().st_mode & 0o077 == 0 for file in data.iterdir())
    assert "ya hay una base" in refused(data, "restore", copy)


def test_the_key_can_already_be_in_its_place(tmp_path: Path, copy: Path) -> None:
    data = empty(tmp_path)
    key = (tmp_path / "antes" / "master.key").read_bytes()
    (data / "master.key").write_bytes(key)
    (data / "master.key").chmod(0o600)

    ok(data, "restore", copy, "--key", tmp_path / "antes" / "master.key")

    assert (data / "master.key").read_bytes() == key


def test_it_does_not_overwrite_another_key(tmp_path: Path, copy: Path) -> None:
    data = empty(tmp_path)
    ok(data, "migrate")
    (data / "kronllm.sqlite3").unlink()

    error = refused(data, "restore", copy, "--key", tmp_path / "antes" / "master.key")

    assert "otra clave maestra" in error
    assert [file.name for file in data.iterdir()] == ["master.key"]


@pytest.mark.parametrize("content", [b"", b"no es una base", b"SQLite format 3\x00" + b"x" * 200])
def test_what_is_not_a_copy_is_refused(tmp_path: Path, content: bytes) -> None:
    data, source = empty(tmp_path), tmp_path / "copia.sqlite3"
    source.write_bytes(content)

    assert "no es una copia de KronLLM" in refused(data, "restore", source)
    assert list(data.iterdir()) == []


def test_another_database_is_not_a_copy(tmp_path: Path) -> None:
    data, source = empty(tmp_path), tmp_path / "copia.sqlite3"
    with closing(sqlite3.connect(source)) as other:
        other.execute("CREATE TABLE django_migrations (app TEXT, name TEXT)")
        other.commit()

    assert "no es una copia de KronLLM" in refused(data, "restore", source)


def test_a_copy_of_a_newer_version_is_refused(tmp_path: Path, copy: Path) -> None:
    with closing(sqlite3.connect(copy)) as newer:
        newer.execute(
            "INSERT INTO django_migrations (app, name, applied) VALUES (?, ?, ?)",
            (
                "usage",
                "9999_futuro",
                "2027-01-01",
            ),
        )
        newer.commit()
    data = empty(tmp_path)

    error = refused(data, "restore", copy, "--key", tmp_path / "antes" / "master.key")

    assert "más nueva" in error
    assert list(data.iterdir()) == []


def test_the_copy_does_not_go_over_the_database(installed: Path) -> None:
    for name in ("kronllm.sqlite3", "kronllm.sqlite3-wal"):
        assert "encima de la base" in refused(installed, "backup", installed / name)


def test_without_its_folder_it_says_where(installed: Path) -> None:
    assert "no se puede escribir" in refused(installed, "backup", installed / "no" / "copia")


def test_with_postgresql_it_is_pg_dump(settings: Any, tmp_path: Path) -> None:
    server = PostgreSQL("localhost", 5432, "kronllm", "kronllm", Secret(""), {})
    settings.KRONLLM = replace(settings.KRONLLM, postgresql=server)

    for attempt in (lambda: backup(tmp_path / "x"), lambda: restore(tmp_path / "x", None)):
        with pytest.raises(InstallationError, match="pg_dump"):
            attempt()


def test_the_leases_of_the_copied_instance_do_not_come_back(
    tmp_path: Path, installed: Path
) -> None:
    # Un ``serve`` de la instancia copiada tenía el papel de gateway cuando se hizo la copia.
    with closing(sqlite3.connect(installed / "kronllm.sqlite3")) as database, database:
        database.execute(
            "INSERT INTO tenancy_lease (name, holder, expires_at) VALUES (?, ?, ?)",
            ("gateway", "otro-equipo:8070", "2999-01-01 00:00:00"),
        )
    copied = tmp_path / "con-arriendo.sqlite3"
    ok(installed, "backup", copied)
    data = empty(tmp_path)
    ok(data, "restore", copied, "--key", installed / "master.key")
    with closing(sqlite3.connect(data / "kronllm.sqlite3")) as database:
        assert database.execute("SELECT COUNT(*) FROM tenancy_lease").fetchone() == (0,)
