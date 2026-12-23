import tomllib
from pathlib import Path

import pytest

from config import cli

ROOT = Path(__file__).parent.parent


def test_version_is_the_one_of_the_package(capsys: pytest.CaptureFixture[str]) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    with pytest.raises(SystemExit) as end:
        cli.main(["--version"])

    assert end.value.code == 0
    assert capsys.readouterr().out == f"kronllm {project['version']}\n"


def test_without_arguments_shows_the_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert "--version" in capsys.readouterr().out
