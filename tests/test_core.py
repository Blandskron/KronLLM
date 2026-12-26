"""T1-01: configuración, clave maestra y cifrado (docs/seguridad.md, A-01 y A-02)."""

import base64
import copy
import logging
import os
import pickle
import threading
from pathlib import Path

import pytest

from core import master_key
from core.cipher import CannotOpen, Cipher, Place, Purpose, UnknownKey
from core.master_key import Keyring, MasterKeyError, MasterKeyMissing
from core.secret import HIDDEN, Secret
from core.settings import ConfigurationError, Settings, load

VALUE = "sk-semilla-que-no-debe-salir"
PLACE = Place(table="credential", row="1", field="value", organization="a")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load({"KRONLLM_DATA_DIR": str(tmp_path)})


def cipher(keyring: Keyring) -> Cipher:
    return Cipher(keyring, Purpose.PROVIDER_CREDENTIAL)


# --- Configuración


def test_the_key_lives_in_the_data_folder(tmp_path: Path) -> None:
    settings = load({"KRONLLM_DATA_DIR": str(tmp_path), "PATH": "x"})

    assert settings.master_key_file == tmp_path / "master.key"
    assert settings.master_key_is_external is False


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"KRONLLM_DATA_DIR": ""},
        {"KRONLLM_DATA_DIR": "relativa"},
        {"KRONLLM_DATA_DIR": os.path.abspath("x"), "KRONLLM_MASTER_KEY_FILE": ""},
        {"KRONLLM_DATA_DIR": os.path.abspath("x"), "KRONLLM_MASTER_KEY": VALUE},
        {"KRONLLM_DATA_DIR": VALUE},
        *(
            {"KRONLLM_DATA_DIR": os.path.abspath("x"), "KRONLLM_DATABASE_URL": url}
            for url in (
                "",
                f"mysql://u:{VALUE}@h/b",
                f"postgresql://u:{VALUE}@h",
                f"postgresql://u:{VALUE}@/b",
                f"postgresql://u:{VALUE}@h:puerto/b",
                f"postgresql://u:{VALUE}@h/b?options=-csearch_path",
                f"postgresql://u:{VALUE}@h/b?sslmode",
                f"postgresql://u:{VALUE}@h/b#x",
            )
        ),
    ],
)
def test_a_wrong_environment_stops_without_showing_values(environment: dict[str, str]) -> None:
    with pytest.raises(ConfigurationError) as error:
        load(environment)

    assert VALUE not in str(error.value)


def test_the_database_address_is_taken_apart(tmp_path: Path) -> None:
    url = "postgresql://ana:a%40b%2F@db.local/kron?sslmode=verify-full"
    server = load({"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_DATABASE_URL": url}).postgresql

    assert server is not None
    assert (server.host, server.port, server.name, server.user) == ("db.local", 5432, "kron", "ana")
    assert server.password.reveal() == "a@b/"
    assert server.options == {"sslmode": "verify-full"}
    assert "a@b" not in repr(server)


def private(folder: Path, value: str) -> frozenset[str]:
    environment = {"KRONLLM_DATA_DIR": str(folder), "KRONLLM_PRIVATE_PROVIDERS": value}
    return load(environment).private_providers


def test_private_providers_are_a_list_of_servers(tmp_path: Path) -> None:
    assert load({"KRONLLM_DATA_DIR": str(tmp_path)}).private_providers == frozenset()
    assert private(tmp_path, "") == frozenset()
    assert private(tmp_path, "Ollama:11434, [::1]:8000,10.0.0.5:80,") == {
        "ollama:11434",
        "[::1]:8000",
        "10.0.0.5:80",
    }


@pytest.mark.parametrize(
    "value",
    ["ollama", "ollama:0", "ollama:x", "*:80", "http://ollama:80", "a:80/x", f"u:{VALUE}@a:80"],
)
def test_a_private_provider_needs_server_and_port(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigurationError, match="servidor:puerto") as error:
        private(tmp_path, f"ollama:11434,{value}")

    assert VALUE not in str(error.value)


# --- Secretos


def test_a_secret_is_not_printed(caplog: pytest.LogCaptureFixture) -> None:
    secret = Secret(VALUE)
    logging.getLogger("prueba").warning("%s %r %s", secret, secret, {"clave": [secret]})

    assert VALUE not in f"{secret} {secret!r} {secret:>40} {caplog.text}"
    assert caplog.text.count(HIDDEN) == 3
    assert secret.reveal() == VALUE


@pytest.mark.parametrize("leak", [pickle.dumps, copy.copy, copy.deepcopy])
def test_a_secret_is_not_serialized(leak: object) -> None:
    with pytest.raises(TypeError):
        leak(Secret(VALUE))  # type: ignore[operator]


# --- Clave maestra


def test_a_missing_key_is_never_replaced(settings: Settings) -> None:
    for _ in range(2):
        with pytest.raises(MasterKeyMissing):
            master_key.load(settings)
    with pytest.raises(MasterKeyMissing):
        master_key.rotate(settings)

    assert list(settings.data_dir.iterdir()) == []


def test_creating_twice_keeps_the_first(settings: Settings) -> None:
    first = master_key.create(settings)

    assert master_key.create(settings).current.id == first.current.id
    assert [path.name for path in settings.data_dir.iterdir()] == ["master.key"]
    if os.name == "posix":
        assert settings.master_key_file.stat().st_mode & 0o777 == 0o600


def test_twenty_starts_at_once_share_one_key(settings: Settings) -> None:
    start, found = threading.Barrier(20), []

    def create() -> None:
        start.wait()
        found.append(master_key.create(settings).current.id)

    threads = [threading.Thread(target=create) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(found) == 20
    assert len(set(found)) == 1


@pytest.mark.parametrize(
    "content",
    [
        "",
        "\n\n",
        "contraseña",
        "kronllm-master-1:corta",
        "kronllm-master-1:" + "A" * 43,
        "kronllm-master-2:" + "A" * 43 + "=",
        ("kronllm-master-1:" + "A" * 43 + "=\n") * 2,
        "\n" * 5000,
    ],
)
def test_a_wrong_file_is_rejected_without_quoting_it(settings: Settings, content: str) -> None:
    settings.master_key_file.write_text(content, encoding="utf-8")

    with pytest.raises(MasterKeyError) as error:
        master_key.load(settings)

    assert "AAAA" not in str(error.value)
    assert "corta" not in str(error.value)


@pytest.mark.skipif(os.name != "posix", reason="Windows no tiene estos permisos")
def test_a_key_open_to_everyone_is_rejected(settings: Settings) -> None:
    master_key.create(settings)
    settings.master_key_file.chmod(0o644)

    with pytest.raises(MasterKeyError):
        master_key.load(settings)


def test_an_external_key_is_read_but_never_written(settings: Settings, tmp_path: Path) -> None:
    mine = master_key.create(settings)
    before = settings.master_key_file.read_bytes()
    external = load(
        {
            "KRONLLM_DATA_DIR": str(tmp_path),
            "KRONLLM_MASTER_KEY_FILE": str(settings.master_key_file),
        }
    )

    assert master_key.load(external).current.id == mine.current.id
    for change in (master_key.create, master_key.rotate):
        with pytest.raises(MasterKeyError):
            change(external)
    with pytest.raises(MasterKeyError):
        master_key.retire(external, mine.current.id)
    assert settings.master_key_file.read_bytes() == before


# --- Cifrado


def test_what_is_sealed_opens_and_shows_nothing(settings: Settings) -> None:
    box = cipher(master_key.create(settings))
    first, second = box.seal(Secret(VALUE), PLACE), box.seal(Secret(VALUE), PLACE)

    assert box.open(first, PLACE).reveal() == VALUE
    assert first != second
    assert VALUE not in first


@pytest.mark.parametrize(
    "other",
    [
        Place("other", "1", "value", "a"),
        Place("credential", "2", "value", "a"),
        Place("credential", "1", "other", "a"),
        Place("credential", "1", "value", "b"),
        # Las mismas letras, repartidas de otra forma.
        Place("credential1", "", "value", "a"),
        Place("credential", "1", "valuea", ""),
    ],
)
def test_a_moved_value_does_not_open(settings: Settings, other: Place) -> None:
    box = cipher(master_key.create(settings))

    with pytest.raises(CannotOpen):
        box.open(box.seal(Secret(VALUE), PLACE), other)


def test_each_purpose_has_its_own_key(settings: Settings) -> None:
    key = master_key.create(settings).current

    derived = {key.derive("a"), key.derive("b"), key.value.reveal()}
    assert len(derived) == 3
    assert key.id not in {value[:6].hex() for value in derived}


def test_any_changed_character_is_noticed(settings: Settings) -> None:
    box = cipher(master_key.create(settings))
    token = box.seal(Secret(VALUE), PLACE)

    changes = [
        token[:position] + letter + token[position + 1 :]
        for position in range(len(token))
        for letter in "ABCDabcd0189-_=."
        if letter != token[position]
    ]
    for changed in changes:
        with pytest.raises(CannotOpen) as error:
            box.open(changed, PLACE)
        assert VALUE not in str(error.value)


@pytest.mark.parametrize(
    "token", ["", "k1", "k1..", "k1.000000000000.AA", "k1.<b>." + "A" * 40, "ñ.ñ.ñ"]
)
def test_garbage_does_not_open(settings: Settings, token: str) -> None:
    with pytest.raises(CannotOpen) as error:
        cipher(master_key.create(settings)).open(token, PLACE)

    assert "<b>" not in str(error.value)


def test_the_format_does_not_change(settings: Settings) -> None:
    """Cifrado con otro código: HKDF escrito con ``hmac``. Si falla, lo ya guardado se pierde."""
    encoded = base64.b64encode(bytes(range(32))).decode()
    settings.master_key_file.write_text(f"kronllm-master-1:{encoded}\n")
    settings.master_key_file.chmod(0o600)
    token = "k1.ccca51978e28.AAAAAAAAAAAAAAAAdyHcE5N4dsqQXFT3XN3hdlfLaIk="

    assert cipher(master_key.load(settings)).open(token, PLACE).reveal() == "hola"


def test_a_whole_rotation(settings: Settings) -> None:
    old = master_key.create(settings)
    token = cipher(old).seal(Secret(VALUE), PLACE)

    both = master_key.rotate(settings)
    assert both.current.id != old.current.id
    assert cipher(both).open(token, PLACE).reveal() == VALUE
    with pytest.raises(MasterKeyError):
        master_key.retire(settings, both.current.id)

    renewed = cipher(both).renew(token, PLACE)
    assert renewed is not None
    assert cipher(both).renew(renewed, PLACE) is None

    new = master_key.retire(settings, old.current.id)
    assert cipher(new).open(renewed, PLACE).reveal() == VALUE
    with pytest.raises(UnknownKey) as error:
        cipher(new).open(token, PLACE)
    assert error.value.key_id == old.current.id
    with pytest.raises(MasterKeyError):
        master_key.retire(settings, old.current.id)


# --- Dirección pública


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://llm.example.com", "https://llm.example.com"),
        ("https://LLM.example.com:8443/", "https://llm.example.com:8443"),
        ("http://[::1]:8070", "http://[::1]:8070"),
    ],
)
def test_the_public_address_has_one_spelling(tmp_path: Path, value: str, expected: str) -> None:
    environment = {"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_PUBLIC_URL": value}

    assert load(environment).public_url == expected


@pytest.mark.parametrize(
    "value",
    [
        *("", "llm.example.com", "ftp://a", "https://", "https://*", "https://.example.com"),
        *("https://a/ruta", "https://a?b=1", f"https://u:{VALUE}@a", "https://a:puerto"),
    ],
)
def test_a_wrong_public_address_stops_the_start(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigurationError) as error:
        load({"KRONLLM_DATA_DIR": str(tmp_path), "KRONLLM_PUBLIC_URL": value})

    assert VALUE not in str(error.value)
