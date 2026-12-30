"""El script de publicación, sin red ni registro: las órdenes se simulan."""

import io
import json
import tarfile
from pathlib import Path

import build_image
import publish_image
import pytest

COMMIT = "a" * 40
VERSION = build_image.reference().partition(":")[2]


DIGEST = "sha256:" + "c" * 64
NAMES = {
    "io.containerd.image.name": f"docker.io/library/kronllm:{VERSION}-amd64",
    "org.opencontainers.image.ref.name": f"{VERSION}-amd64",
}


def save(archive: Path, name: str = "index.json") -> None:
    """Un archivo como el de ``docker save`` en la CI, con la marca que deja allí Docker."""
    notes = {"containerd.io/distribution.source.docker.io": "library/kronllm"} | NAMES
    index = {"schemaVersion": 2, "manifests": [{"digest": DIGEST, "annotations": notes}]}
    with tarfile.open(archive, "w") as tar:
        folder = tarfile.TarInfo("blobs")
        folder.type = tarfile.DIRTYPE
        tar.addfile(folder)
        for path, data in (("blobs/capa", b"capa"), (name, json.dumps(index).encode())):
            member = tarfile.TarInfo(path)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


class Fake:
    """Responde como gh y docker. Guarda cada orden."""

    def __init__(self, conclusion: str = "success", arm64: str = "success", **labels: str) -> None:
        self.commands: list[list[str]] = []
        self.loaded: list[dict[str, bytes]] = []
        self.main, self.registry = COMMIT, "not found"
        self.conclusion, self.arm64 = conclusion, arm64
        self.labels = {
            "org.opencontainers.image.version": VERSION,
            "org.opencontainers.image.revision": COMMIT,
        } | labels

    def __call__(self, command: list[str]) -> str:
        self.commands.append(command)
        match command[:3]:
            case ["gh", "run", "list"]:
                return json.dumps([{"databaseId": 7, "status": "completed"}])
            case ["gh", "run", "view"]:
                jobs = [
                    {"name": "image (amd64, ubuntu-24.04)", "conclusion": "success"},
                    {"name": "image (arm64, ubuntu-24.04-arm)", "conclusion": self.arm64},
                ]
                return json.dumps({"headSha": COMMIT, "conclusion": self.conclusion, "jobs": jobs})
            case ["gh", "run", "download"]:
                folder = Path(command[command.index("--dir") + 1])
                folder.mkdir(parents=True)
                (folder / "sbom.cdx.json").write_text("{}")
                save(folder / f"kronllm-{folder.name}.tar")
                return ""
            case ["docker", "load", "--input"]:
                with tarfile.open(command[3]) as tar:
                    files = {m.name: tar.extractfile(m) for m in tar if m.isfile()}
                    self.loaded.append({name: f.read() for name, f in files.items() if f})
                return ""
            case ["docker", "image", "inspect"]:
                arch = command[3].rpartition("-")[2]
                return json.dumps([{"Architecture": arch, "Config": {"Labels": self.labels}}])
            case ["git", "ls-remote", "origin"]:
                return f"{self.main}\trefs/heads/main\n"
        asked = command[:4] == ["docker", "buildx", "imagetools", "inspect"] and not self.pushed()
        if asked and self.registry:
            raise publish_image.Refused(f"Falló «docker»: ERROR: {self.registry}")
        return ""

    def pushed(self) -> list[list[str]]:
        return [c for c in self.commands if c[:2] == ["docker", "push"] or c[3:4] == ["create"]]


@pytest.fixture(autouse=True)
def committed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_image, "revision", lambda: COMMIT)
    monkeypatch.setattr(build_image, "containerd_store", lambda: True)


def publish(fake: Fake, answer: str = "blandskron/kronllm:" + VERSION, **kwargs: object) -> int:
    defaults: dict[str, object] = {"ask": lambda _: answer, "interactive": lambda: True}
    return publish_image.main(
        ["--repository", "blandskron/kronllm"],
        call=fake,
        **(defaults | kwargs),  # type: ignore[arg-type]
    )


def test_publishes_the_index_of_both_after_typing_the_tag() -> None:
    fake = Fake()

    assert publish(fake) == 0

    tag = f"blandskron/kronllm:{VERSION}"
    assert ["docker", "push", f"{tag}-amd64"] in fake.commands
    assert ["docker", "push", f"{tag}-arm64"] in fake.commands
    create = next(c for c in fake.commands if c[:4] == ["docker", "buildx", "imagetools", "create"])
    assert create[create.index("--tag") + 1] == tag
    assert create[-2:] == [f"{tag}-amd64", f"{tag}-arm64"]
    assert not any("latest" in part for c in fake.commands for part in c)


def test_docker_never_looks_for_the_layers_in_a_foreign_repository() -> None:
    """Con la marca de ``library/kronllm``, Docker Hub rechaza la subida."""
    fake = Fake()

    assert publish(fake) == 0

    assert len(fake.loaded) == 2
    for files in fake.loaded:
        assert files["blobs/capa"] == b"capa"
        [image] = json.loads(files["index.json"])["manifests"]
        assert image == {"digest": DIGEST, "annotations": NAMES}


def test_an_archive_that_is_not_an_image_is_refused(tmp_path: Path) -> None:
    save(tmp_path / "x.tar", name="otro.json")

    with pytest.raises(publish_image.Refused):
        publish_image.forget_source(tmp_path / "x.tar")


def latest(fake: Fake, confirm: str = "blandskron/kronllm:latest") -> int:
    return publish_image.main(
        ["--repository", "blandskron/kronllm", "--latest", "--confirm", confirm], call=fake
    )


def test_latest_moves_without_touching_the_version() -> None:
    fake = Fake()
    fake.registry = ""  # La versión estable ya está publicada.

    assert latest(fake) == 0

    tag = "blandskron/kronllm:latest"
    pushed = [c[2] for c in fake.commands if c[:2] == ["docker", "push"]]
    assert pushed == [f"{tag}-amd64", f"{tag}-arm64"]
    create = next(c for c in fake.pushed() if c[3:4] == ["create"])
    assert create[create.index("--tag") + 1] == tag
    assert not any(f"blandskron/kronllm:{VERSION}" in part for c in fake.commands for part in c)


def test_latest_is_only_the_last_commit_of_main() -> None:
    fake = Fake()
    fake.main = "b" * 40

    assert latest(fake) == 1
    assert fake.pushed() == []


def test_latest_needs_its_own_tag() -> None:
    fake = Fake()

    assert latest(fake, f"blandskron/kronllm:{VERSION}") == 1
    assert fake.pushed() == []


@pytest.mark.parametrize("registry", ["", "unauthorized"], ids=["published", "no-answer"])
def test_a_published_version_is_never_replaced(registry: str) -> None:
    fake = Fake()
    fake.registry = registry

    assert publish(fake) == 1
    assert fake.pushed() == []


@pytest.mark.parametrize("answer", ["", "s", "sí", "blandskron/kronllm:latest"])
def test_nothing_is_published_without_the_exact_tag(answer: str) -> None:
    fake = Fake()

    assert publish(fake, answer) == 1
    assert fake.pushed() == []


def test_nothing_is_published_without_a_terminal() -> None:
    fake = Fake()

    assert publish(fake, interactive=lambda: False) == 1
    assert fake.commands == []


@pytest.mark.parametrize(
    ("given", "published"),
    [(f"blandskron/kronllm:{VERSION}", True), ("blandskron/kronllm:latest", False), ("", False)],
)
def test_the_owner_can_give_the_exact_tag_beforehand(given: str, published: bool) -> None:
    fake = Fake()

    code = publish_image.main(
        ["--repository", "blandskron/kronllm", "--confirm", given],
        call=fake,
        ask=lambda _: pytest.fail("no pregunta"),
        interactive=lambda: False,
    )

    assert code == (0 if published else 1)
    assert bool(fake.pushed()) is published


@pytest.mark.parametrize(
    "fake",
    [
        Fake(conclusion="failure"),
        Fake(arm64="failure"),
        Fake(**{"org.opencontainers.image.revision": "b" * 40}),
        Fake(**{"org.opencontainers.image.version": "0.0.1"}),
    ],
    ids=["ci-failed", "arm64-failed", "other-commit", "other-version"],
)
def test_only_what_the_ci_tested_from_this_commit(fake: Fake) -> None:
    assert publish(fake) == 1
    assert fake.pushed() == []


def test_a_dirty_tree_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_image, "revision", lambda: COMMIT + "-dirty")
    fake = Fake()

    assert publish(fake) == 1
    assert fake.commands == []


def test_the_build_carries_oci_metadata() -> None:
    command = build_image.command("kronllm:1.2.3", "linux/arm64", sbom=True)

    assert "VERSION=1.2.3" in command
    assert f"REVISION={COMMIT}" in command
    assert any(part.startswith("CREATED=") for part in command)
    assert command[command.index("--platform") + 1] == "linux/arm64"
    assert command[command.index("--attest") + 1] == "type=sbom"
