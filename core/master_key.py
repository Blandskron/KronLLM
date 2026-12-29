"""La clave maestra: un archivo fuera de la base de datos (ADR-13).

Una clave por línea, ``kronllm-master-1:<base64>``. La primera cifra; las demás solo abren lo
antiguo mientras dura una rotación:

1. ``rotate`` pone una nueva delante.
2. Se vuelve a cifrar cada fila con ``Cipher.renew``.
3. ``retire`` quita la vieja.

Sin este archivo, lo cifrado no se recupera. Por eso **nunca se crea al no encontrarlo**: crear
otra escondería la pérdida. Solo la crea la instalación, con ``create``.
"""

import base64
import binascii
import os
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.secret import Secret
from core.settings import ConfigurationError, Settings

LABEL = "kronllm-master-1"
SIZE = 32
MAX_FILE = 4096


class MasterKeyError(ConfigurationError):
    """La clave maestra falta, no se puede leer o no tiene el formato esperado."""


class MasterKeyMissing(MasterKeyError):
    """No hay archivo. En una instalación con datos es una pérdida, no un primer arranque."""


def _derive(key: Secret[bytes], info: str) -> bytes:
    """HKDF-SHA256. Sin sal: la clave de partida ya es aleatoria y uniforme (RFC 5869, 3.1)."""
    return HKDF(SHA256(), SIZE, salt=None, info=info.encode()).derive(key.reveal())


@dataclass(frozen=True)
class MasterKey:
    value: Secret[bytes]
    # Dice qué clave cifró cada dato sin revelar nada de ella.
    id: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _derive(self.value, "kronllm/1/id")[:6].hex())

    def derive(self, purpose: str) -> bytes:
        """La clave de un propósito. Con una de ellas no se obtiene otra ni la maestra."""
        return _derive(self.value, f"kronllm/1/purpose/{purpose}")


@dataclass(frozen=True)
class Keyring:
    """La clave actual y las que aún abren datos antiguos."""

    keys: tuple[MasterKey, ...]

    @property
    def current(self) -> MasterKey:
        return self.keys[0]

    def find(self, key_id: str) -> MasterKey | None:
        return next((key for key in self.keys if key.id == key_id), None)


def _new() -> MasterKey:
    return MasterKey(Secret(secrets.token_bytes(SIZE)))


def _dump(keys: tuple[MasterKey, ...]) -> bytes:
    lines = (f"{LABEL}:{base64.b64encode(key.value.reveal()).decode()}\n" for key in keys)
    return "".join(lines).encode()


def _parse(data: bytes) -> Keyring:
    keys: list[MasterKey] = []
    for number, line in enumerate(data.splitlines(), start=1):
        if not line.strip():
            continue
        label, _, encoded = line.strip().partition(b":")
        try:
            value = base64.b64decode(encoded, validate=True)
        except binascii.Error:
            value = b""
        if label != LABEL.encode() or len(value) != SIZE:
            # «from None» no basta: el error original no debe existir, porque cita la línea.
            raise MasterKeyError(f"clave maestra: la línea {number} no tiene el formato esperado")
        keys.append(MasterKey(Secret(value)))
    if not keys:
        raise MasterKeyError("clave maestra: el archivo está vacío")
    if len({key.id for key in keys}) != len(keys):
        raise MasterKeyError("clave maestra: hay una clave repetida")
    return Keyring(tuple(keys))


def load(settings: Settings) -> Keyring:
    path = settings.master_key_file
    try:
        with path.open("rb") as file:
            mode = os.fstat(file.fileno()).st_mode
            data = file.read(MAX_FILE + 1)
    except FileNotFoundError:
        raise MasterKeyMissing(
            f"clave maestra: no existe {path}. Si ya había datos, recupérala de tu copia: "
            "sin ella no se pueden abrir las credenciales guardadas"
        ) from None
    except OSError as error:
        raise MasterKeyError(f"clave maestra: no se puede leer {path}: {error.strerror}") from None
    # Los permisos de un secreto montado los decide el orquestador. En Windows no significan nada.
    if os.name == "posix" and not settings.master_key_is_external and mode & stat.S_IRWXO:
        raise MasterKeyError(f"clave maestra: cualquiera puede acceder a {path}; usa chmod 600")
    if len(data) > MAX_FILE:
        raise MasterKeyError("clave maestra: el archivo es demasiado grande")
    return _parse(data)


def read(source: Path) -> Keyring:
    """La clave guardada aparte, para restaurar una copia. Sus permisos los decide quien la trae."""
    try:
        with source.open("rb") as file:
            data = file.read(MAX_FILE + 1)
    except OSError as error:
        raise MasterKeyError(
            f"clave maestra: no se puede leer {source}: {error.strerror}"
        ) from None
    if len(data) > MAX_FILE:
        raise MasterKeyError("clave maestra: el archivo es demasiado grande")
    return _parse(data)


def _write_aside(path: Path, data: bytes) -> Path:
    """Copia completa y en disco junto al destino: nadie llega a ver un archivo a medias."""
    aside = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    descriptor = os.open(
        aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
    )
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    return aside


def _sync_folder(folder: Path) -> None:
    """En POSIX, el nombre nuevo solo sobrevive a un corte si también se guarda la carpeta."""
    if os.name == "posix":
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _own(settings: Settings) -> Path:
    if settings.master_key_is_external:
        raise MasterKeyError("clave maestra: es externa; cámbiala donde se gestiona")
    return settings.master_key_file


def create(settings: Settings) -> Keyring:
    """Primera instalación. Con varios procesos a la vez, todos acaban con la misma clave."""
    path = _own(settings)
    try:
        aside = _write_aside(path, _dump((_new(),)))
        try:
            # «link» falla si el destino existe; «replace» pisaría la clave de otro proceso.
            os.link(aside, path)
        except FileExistsError:
            pass
        finally:
            aside.unlink()
        _sync_folder(path.parent)
    except OSError as error:
        raise MasterKeyError(f"clave maestra: no se puede crear {path}: {error.strerror}") from None
    return load(settings)


def adopt(settings: Settings, keyring: Keyring) -> None:
    """Restaurar: pone la clave de una copia donde no hay ninguna. Nunca pisa otra."""
    path = _own(settings)
    try:
        aside = _write_aside(path, _dump(keyring.keys))
        try:
            os.link(aside, path)
        finally:
            aside.unlink()
        _sync_folder(path.parent)
    except FileExistsError:
        raise MasterKeyError(f"clave maestra: ya hay una en {path}, y no se pisa") from None
    except OSError as error:
        raise MasterKeyError(f"clave maestra: no se puede crear {path}: {error.strerror}") from None


def _replace(settings: Settings, keys: tuple[MasterKey, ...]) -> Keyring:
    path = _own(settings)
    try:
        aside = _write_aside(path, _dump(keys))
        try:
            aside.replace(path)
        except OSError:
            aside.unlink()
            raise
        _sync_folder(path.parent)
    except OSError as error:
        raise MasterKeyError(
            f"clave maestra: no se puede guardar {path}: {error.strerror}"
        ) from None
    return load(settings)


def rotate(settings: Settings) -> Keyring:
    """Añade una clave nueva y conserva las demás. Quien llama garantiza que nadie más rota."""
    _own(settings)
    return _replace(settings, (_new(), *load(settings).keys))


def retire(settings: Settings, key_id: str) -> Keyring:
    """Quita una clave antigua. **Antes** hay que comprobar que ya no cifra ninguna fila."""
    _own(settings)
    keyring = load(settings)
    if keyring.current.id == key_id:
        raise MasterKeyError("clave maestra: la actual no se puede retirar")
    if keyring.find(key_id) is None:
        raise MasterKeyError("clave maestra: no hay ninguna con ese identificador")
    return _replace(settings, tuple(key for key in keyring.keys if key.id != key_id))
