"""La documentación no enlaza ni cita lo que no existe, y el manual dice lo que hace el código."""

import re
from functools import cache
from pathlib import Path
from urllib.parse import unquote

import pytest

from gateway.chat_completions import FIELDS

ROOT = Path(__file__).parent.parent
PAGES = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]
FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
TASK = re.compile(r"\bT\d+-\d{2}\b")


def prose(page: Path) -> str:
    return FENCE.sub("", page.read_text(encoding="utf-8"))


@cache
def anchors(page: Path) -> set[str]:
    """Los apartados como los nombra GitHub."""
    titles = re.findall(r"^#+ (.+)$", prose(page), re.MULTILINE)
    plain = [re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).strip().lower() for title in titles]
    return {re.sub(r"[^\w\- ]", "", title).replace(" ", "-") for title in plain}


def broken(page: Path) -> list[str]:
    wrong = []
    for link in re.findall(r"\]\((?!https?:|mailto:)([^)\s]+)\)", prose(page)):
        name, _, anchor = unquote(link).partition("#")
        target = page.parent / name if name else page
        if not target.exists() or (
            anchor and target.suffix == ".md" and anchor not in anchors(target)
        ):
            wrong.append(link)
    return wrong


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.relative_to(ROOT).as_posix())
def test_every_link_leads_somewhere(page: Path) -> None:
    assert broken(page) == []


def test_a_broken_link_is_detected(tmp_path: Path) -> None:
    page = tmp_path / "a.md"
    page.write_text("# Uno\n[a](#uno) [b](#dos) [c](nada.md)\n", encoding="utf-8")

    assert broken(page) == ["#dos", "nada.md"]


def test_no_task_waits_for_a_later_one() -> None:
    """El orden de la tabla es el turno: lo que depende de otra tarea va después de ella."""
    roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    rows = re.findall(
        r"^\| (T\d+-\d{2}) \| [^|]+ \| ([^|]+) \| .+ \| [SML] \|$", roadmap, re.MULTILINE
    )
    seen: set[str] = set()
    for task, needs in rows:
        assert set(TASK.findall(needs)) <= seen, task
        seen.add(task)

    assert seen


def test_the_manual_lists_the_fields_of_the_code() -> None:
    manual = (ROOT / "docs/integrar.md").read_text(encoding="utf-8")
    (line,) = re.findall(r"^\*\*Campos admitidos:\*\* (.+)$", manual, re.MULTILINE)

    assert set(re.findall(r"`(\w+)`", line)) == FIELDS


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.relative_to(ROOT).as_posix())
def test_every_task_is_in_the_roadmap(page: Path) -> None:
    roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    known = set(re.findall(r"^\| (T\d+-\d{2}) ", roadmap, re.MULTILINE))
    for done in re.findall(r"^\*\*Hecho:\*\* (.+)$", roadmap, re.MULTILINE):
        known |= set(TASK.findall(done))

    assert set(TASK.findall(prose(page))) <= known
