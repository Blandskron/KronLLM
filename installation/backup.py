"""Copia y restauración de la base, con la clave maestra aparte (A-01).

La copia no lleva la clave maestra: quien tenga las dos abre las credenciales. Restaurar exige la
de cuando se hizo la copia, y comprueba que abre cada credencial antes de dar nada por bueno.

Solo SQLite. Con PostgreSQL, la copia es la de ``pg_dump``.
"""

import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.db.migrations.loader import MigrationLoader

from audit.services import record
from catalog import services as catalog
from core import master_key
from core.master_key import Keyring, MasterKeyMissing
from installation.services import InstallationError, is_migrated
from tenancy.models import Lease

POSTGRESQL = "con PostgreSQL, la copia la hacen pg_dump y pg_restore; la clave maestra, aparte"
# Lo que acompaña a una base SQLite mientras se usa.
COMPANIONS = ("-wal", "-shm", "-journal")
NOT_A_COPY = "no es una copia de KronLLM, o está dañada"


def _database() -> Path:
    if settings.KRONLLM.postgresql is not None:
        raise InstallationError(POSTGRESQL)
    return Path(connection.settings_dict["NAME"])


def _files(database: Path) -> list[Path]:
    return [database, *(database.with_name(database.name + end) for end in COMPANIONS)]


def _settle(file: Path) -> None:
    """En disco, y en POSIX también su nombre: que un corte no deje media copia."""
    # Para escribir: en Windows, sin ese permiso no se puede forzar a disco.
    with file.open("r+b") as opened:
        os.fsync(opened.fileno())
    if os.name == "posix":
        descriptor = os.open(file.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _copy(source: sqlite3.Connection, folder: Path) -> Path:
    """Una base entera, de un solo archivo, junto a su destino y solo para su dueño."""
    aside = folder / f".kronllm-{secrets.token_hex(8)}.sqlite3"
    os.close(os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        with closing(sqlite3.connect(aside)) as copy:
            source.backup(copy)
            # Sin el diario aparte: la copia es un archivo, y nada más.
            copy.execute("PRAGMA journal_mode=DELETE")
            if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise InstallationError("la copia ha salido dañada: repite la orden")
        _settle(aside)
    except BaseException:
        aside.unlink(missing_ok=True)
        raise
    return aside


def backup(destination: Path) -> Keyring:
    """Copia coherente aunque ``serve`` esté escribiendo. Devuelve la clave que la abre."""
    database = _database()
    keyring = master_key.load(settings.KRONLLM)
    if not is_migrated():
        raise InstallationError("la base no está al día: ejecuta «kronllm migrate»")
    target = destination.absolute()
    if target in _files(database.absolute()):
        raise InstallationError("la copia no puede ir encima de la base")
    connection.ensure_connection()
    try:
        aside = _copy(connection.connection, target.parent)
        try:
            aside.replace(target)
        except BaseException:
            aside.unlink(missing_ok=True)
            raise
        _settle(target)
    except OSError as error:
        raise InstallationError(f"no se puede escribir {destination}: {error.strerror}") from None
    return keyring


def _inspect(copy: sqlite3.Connection) -> None:
    """Que sea una base de KronLLM, entera y de esta versión o de una anterior."""
    try:
        if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise InstallationError(NOT_A_COPY)
        applied = set(copy.execute("SELECT app, name FROM django_migrations"))
        copy.execute("SELECT id FROM installation_installation").fetchall()
    except sqlite3.DatabaseError:
        raise InstallationError(NOT_A_COPY) from None
    if not applied <= set(MigrationLoader(None, ignore_no_migrations=True).graph.nodes):
        raise InstallationError("la copia es de una versión más nueva de KronLLM: usa esa")


def _key(given: Path | None) -> bool:
    """La deja en su sitio si hace falta. Devuelve si la ha puesto esta orden."""
    if given is None:
        try:
            master_key.load(settings.KRONLLM)
        except MasterKeyMissing:
            raise InstallationError(
                "falta la clave maestra de esa copia: dala con --key, o ponla en "
                f"{settings.KRONLLM.master_key_file}"
            ) from None
        return False
    keyring = master_key.read(given)
    try:
        present = master_key.load(settings.KRONLLM)
    except MasterKeyMissing:
        master_key.adopt(settings.KRONLLM, keyring)
        return True
    if [key.id for key in present.keys] != [key.id for key in keyring.keys]:
        raise InstallationError(
            f"ya hay otra clave maestra en {settings.KRONLLM.master_key_file}, y no se pisa"
        )
    return False


def restore(source: Path, key: Path | None) -> None:
    """En una carpeta de datos sin base. Si algo falla, la deja como estaba."""
    database = _database()
    if any(file.exists() for file in _files(database)):
        raise InstallationError(
            f"ya hay una base en {database.parent}: restaura en una carpeta de datos sin ella"
        )
    try:
        opened = sqlite3.connect(f"{source.absolute().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        raise InstallationError(f"no se puede leer {source}") from None
    with closing(opened) as copy:
        _inspect(copy)
        placed = _key(key)
        connections.close_all()
        try:
            try:
                aside = _copy(copy, database.parent)
            except sqlite3.DatabaseError:
                raise InstallationError(NOT_A_COPY) from None
            try:
                # «link» falla si otro proceso ya ha creado la base: no se pisa.
                os.link(aside, database)
            finally:
                aside.unlink()
            _settle(database)
            _check()
        except BaseException:
            _undo(database, placed)
            raise


def _check() -> None:
    # Una copia de una versión anterior se pone al día aquí.
    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic():
        if unreadable := catalog.unreadable_credentials():
            raise InstallationError(
                f"la clave maestra no abre las credenciales de {', '.join(unreadable)}: "
                "usa la de cuando se hizo la copia"
            )
        # Los arrendamientos eran de los procesos de la instancia copiada, no de esta (T5-01).
        Lease.objects.all().delete()
        record("backup.restore", master_key.load(settings.KRONLLM).current.id)


def _undo(database: Path, placed: bool) -> None:
    connections.close_all()
    for file in _files(database):
        file.unlink(missing_ok=True)
    if placed:
        settings.KRONLLM.master_key_file.unlink(missing_ok=True)
