"""T1-03: lo que cambia en Django según cómo se despliegue."""

import os
import runpy
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from core import master_key
from core.settings import load

ROOT = Path(__file__).parent.parent


def django(folder: Path, **extra: str) -> dict[str, Any]:
    environment = {"KRONLLM_DATA_DIR": str(folder), **extra}
    with mock.patch.dict(os.environ, environment, clear=True):
        return runpy.run_path(str(ROOT / "config" / "settings.py"))


def test_without_address_only_this_machine_enters(tmp_path: Path) -> None:
    settings = django(tmp_path)

    assert settings["ALLOWED_HOSTS"] == ["localhost", "127.0.0.1", "[::1]"]
    assert settings["CSRF_TRUSTED_ORIGINS"] == []


@pytest.mark.parametrize(
    ("address", "host"),
    [
        ("https://llm.example.com", "llm.example.com"),
        ("https://llm.example.com:8443", "llm.example.com"),
        ("https://[2001:db8::1]:8443", "[2001:db8::1]"),
        ("https://[2001:db8::1]", "[2001:db8::1]"),
    ],
)
def test_with_https_cookies_need_it(tmp_path: Path, address: str, host: str) -> None:
    settings = django(tmp_path, KRONLLM_PUBLIC_URL=address)

    assert settings["ALLOWED_HOSTS"] == [host]
    assert settings["CSRF_TRUSTED_ORIGINS"] == [address]
    for cookie in ("SESSION", "CSRF"):
        assert settings[f"{cookie}_COOKIE_SECURE"] is True
        assert settings[f"{cookie}_COOKIE_NAME"].startswith("__Host-")


def test_without_https_cookies_still_work(tmp_path: Path) -> None:
    settings = django(tmp_path, KRONLLM_PUBLIC_URL="http://10.0.0.5:8070")

    assert settings["ALLOWED_HOSTS"] == ["10.0.0.5"]
    assert settings["SESSION_COOKIE_SECURE"] is False
    assert settings["SESSION_COOKIE_NAME"] == "kronllm_session"


def test_the_signing_key_follows_the_master_key(tmp_path: Path) -> None:
    assert django(tmp_path)["SECRET_KEY"] == ""

    first = master_key.create(load({"KRONLLM_DATA_DIR": str(tmp_path)})).current
    before = django(tmp_path)
    assert len(before["SECRET_KEY"]) == 64
    assert before["SECRET_KEY"] != first.value.reveal().hex()

    configuration = load({"KRONLLM_DATA_DIR": str(tmp_path)})
    master_key.rotate(configuration)
    after = django(tmp_path)
    assert after["SECRET_KEY"] != before["SECRET_KEY"]
    assert after["SECRET_KEY_FALLBACKS"] == [before["SECRET_KEY"]]

    master_key.retire(configuration, first.id)
    assert django(tmp_path)["SECRET_KEY_FALLBACKS"] == []
