"""La documentación no enlaza ni cita lo que no existe, y el manual dice lo que hace el código."""

import importlib
import re
from functools import cache
from pathlib import Path
from urllib.parse import unquote

import pytest

from config.cli import CODES, NOT_READY
from gateway.chat_completions import FIELDS
from gateway.errors import UPSTREAM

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
    """El roadmap es la única lista, y solo tiene lo que falta."""
    roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    known = set(re.findall(r"^\| (T\d+-\d{2}) ", roadmap, re.MULTILINE))

    assert set(TASK.findall(prose(page))) <= known


def codes_in(table: str) -> set[str]:
    """Los códigos de la primera columna de una tabla del manual."""
    return set(re.findall(r"`([a-z_]+)`", "\n".join(re.findall(r"^\| ([^|]+) \|", table, re.M))))


def section(title: str) -> str:
    manual = prose(ROOT / "docs/integrar.md")
    start = manual.index(title)
    return manual[start : manual.index("\n#", start + len(title))]


def test_the_manual_explains_every_error_of_the_api() -> None:
    """T1-15: los de ``ApiError`` y los de cada fallo de un proveedor."""
    source = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "gateway").glob("*.py"))
    raised = set(re.findall(r'ApiError\(\d{3}, "([a-z_]+)"', source))
    raised |= {failure.code for failure in UPSTREAM.values()}

    assert codes_in(section("### Rutas y errores")) >= raised
    assert len(raised) > 20


def test_the_manual_explains_every_error_of_the_orders() -> None:
    assert codes_in(section("### Errores de las órdenes")) == {code for _, code in CODES} | {
        NOT_READY
    }


def test_each_code_of_an_order_names_a_real_failure_once() -> None:
    """Una subclase antes que su clase: si no, se llevaría el código de la otra."""
    kinds = []
    for name, _ in CODES:
        module, _, attribute = name.rpartition(".")
        kinds.append(getattr(importlib.import_module(module), attribute))
    for earlier, kind in enumerate(kinds):
        assert issubclass(kind, Exception)
        assert not any(issubclass(kind, before) for before in kinds[:earlier]), kind
