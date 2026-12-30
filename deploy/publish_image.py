"""Publica bajo una etiqueta las imágenes ``amd64`` y ``arm64`` que probó la CI.

Uso: ``python deploy/publish_image.py --repository blandskron/kronllm [--latest] [--run <id>]``

No construye nada. Descarga con ``gh`` los artefactos de la ejecución de CI del commit actual,
que debe haber pasado entera, y comprueba que cada imagen sea de su arquitectura, de esta
versión y de este commit. Después enseña lo que hará y **solo publica si se escribe la
etiqueta completa**, o si se da con ``--confirm``: lo hace el flujo ``publish.yml``, que solo
lanza el propietario a mano. No hay forma de saltarse la etiqueta.

``--latest`` mueve la etiqueta ``latest`` a lo último de ``main``. Sin ella se publica la versión
del paquete, que es estable e inmutable: si ya está en el registro, se rechaza.

Sube cada imagen con su SBOM adjunto (``<etiqueta>-amd64`` y ``<etiqueta>-arm64``) y crea
el índice ``<etiqueta>`` que apunta a las dos. Necesita el almacén de containerd en Docker, que
conserva el SBOM al cargar la imagen, y haber entrado en el registro con ``docker login``.
"""

import argparse
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import build_image

ARCHITECTURES = ("amd64", "arm64")
WORKFLOW = "ci.yml"
# Etiquetas de los trabajos de la imagen en ci.yml.
JOBS = {arch: f"image ({arch}" for arch in ARCHITECTURES}
# Marca con la que Docker apunta de qué repositorio salió una imagen.
SOURCE = "containerd.io/distribution.source."

type Runner = Callable[[list[str]], str]


class Refused(Exception):
    """No se publica. El mensaje dice por qué."""


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, encoding="utf-8", check=False)
    if result.returncode != 0:
        raise Refused(f"Falló «{' '.join(command[:3])}»: {result.stderr.strip()[:500]}")
    return result.stdout


@dataclass
class Plan:
    repository: str
    version: str
    commit: str
    run_id: str
    images: dict[str, str]  # arquitectura -> imagen local cargada
    latest: bool = False

    @property
    def tag(self) -> str:
        return f"{self.repository}:{'latest' if self.latest else self.version}"

    def describe(self) -> str:
        lines = [
            f"Índice {self.tag}, del commit {self.commit} (CI {self.run_id}):",
            *(f"  {arch}: {self.tag}-{arch} con su SBOM" for arch in self.images),
            "Sustituye a la anterior." if self.latest else "Versión estable: no se podrá cambiar.",
            "Licencia Apache-2.0.",
        ]
        return "\n".join(lines)


def ci_run(commit: str, run_id: str | None, call: Runner) -> str:
    """La ejecución de CI del commit, con los dos trabajos de la imagen aprobados."""
    if run_id is None:
        listed = call(
            ["gh", "run", "list", "--workflow", WORKFLOW, "--commit", commit, "--json",
             "databaseId,status,conclusion", "--limit", "1"]
        )  # fmt: skip
        runs = json.loads(listed)
        if not runs:
            raise Refused(f"La CI no ha probado el commit {commit}.")
        run_id = str(runs[0]["databaseId"])
    found = json.loads(call(["gh", "run", "view", run_id, "--json", "headSha,conclusion,jobs"]))
    if found["headSha"] != commit:
        raise Refused(f"La ejecución {run_id} es de otro commit.")
    if found["conclusion"] != "success":
        raise Refused(f"La ejecución {run_id} no terminó bien: {found['conclusion']}.")
    for arch, prefix in JOBS.items():
        jobs = [job for job in found["jobs"] if job["name"].startswith(prefix)]
        if not jobs or any(job["conclusion"] != "success" for job in jobs):
            raise Refused(f"La imagen {arch} no pasó sus pruebas en la ejecución {run_id}.")
    return run_id


def forget_source(archive: Path) -> None:
    """Quita de ``index.json`` el repositorio del que Docker cree que salió la imagen.

    La CI la llama ``kronllm``, que para Docker es ``library/kronllm`` en Docker Hub, un repositorio
    ajeno. Al subirla intenta reutilizar sus capas, Docker Hub lo rechaza y Docker 28 se detiene con
    ``insufficient_scope``. La marca está fuera de la imagen: su digest no cambia.
    """
    clean = archive.with_suffix(".clean")
    found = False
    with tarfile.open(archive, "r:") as old, tarfile.open(clean, "w") as new:
        for member in old:
            content = old.extractfile(member) if member.isfile() else None
            if content and member.name == "index.json":
                found = True
                index = json.load(content)
                for image in index["manifests"]:
                    notes = image.get("annotations") or {}
                    image["annotations"] = {
                        name: value for name, value in notes.items() if not name.startswith(SOURCE)
                    }
                data = json.dumps(index).encode()
                member.size = len(data)
                content = io.BytesIO(data)
            new.addfile(member, content)
    if not found:
        raise Refused(f"{archive.name} no es una imagen OCI.")
    clean.replace(archive)


def load(run_id: str, version: str, commit: str, folder: Path, call: Runner) -> dict[str, str]:
    """Descarga y carga cada imagen; comprueba arquitectura, versión, commit y SBOM."""
    images = {}
    for arch in ARCHITECTURES:
        target = folder / arch
        call(["gh", "run", "download", run_id, "--name", f"image-{arch}", "--dir", str(target)])
        if not (target / "sbom.cdx.json").is_file():
            raise Refused(f"Falta el SBOM de {arch}.")
        archive = target / f"kronllm-{arch}.tar"
        forget_source(archive)
        call(["docker", "load", "--input", str(archive)])
        image = f"kronllm:{version}-{arch}"
        seen = json.loads(call(["docker", "image", "inspect", image]))[0]
        labels = seen["Config"].get("Labels") or {}
        if seen["Architecture"] != arch:
            raise Refused(f"{image} es de {seen['Architecture']}.")
        if labels.get("org.opencontainers.image.version") != version:
            raise Refused(f"{image} no es de la versión {version}.")
        if labels.get("org.opencontainers.image.revision") != commit:
            raise Refused(f"{image} no se construyó desde el commit {commit}.")
        images[arch] = image
    return images


def on_main(commit: str, call: Runner) -> None:
    """``latest`` es lo último de ``main`` en GitHub, no otro commit que pasara la CI."""
    head = call(["git", "ls-remote", "origin", "refs/heads/main"]).split()
    if not head or head[0] != commit:
        raise Refused(f"El commit {commit} no es el último de main en GitHub.")


def not_published(tag: str, call: Runner) -> None:
    """Una versión no se sobrescribe. Si el registro no contesta, tampoco se publica."""
    try:
        call(["docker", "buildx", "imagetools", "inspect", tag])
    except Refused as reason:
        if str(reason).rstrip().endswith("not found"):
            return
        raise
    raise Refused(f"{tag} ya está publicada y no se cambia. Sube la versión o usa --latest.")


def publish(plan: Plan, call: Runner) -> str:
    sources = []
    for arch, image in plan.images.items():
        target = f"{plan.tag}-{arch}"
        call(["docker", "tag", image, target])
        # Sin --platform: sube el índice de la imagen, que lleva el SBOM adjunto.
        call(["docker", "push", target])
        sources.append(target)
    annotations = []
    for name, value in (
        ("title", "KronLLM"),
        ("source", "https://github.com/Blandskron/KronLLM"),
        ("version", plan.version),
        ("revision", plan.commit),
    ):
        annotations += ["--annotation", f"index:org.opencontainers.image.{name}={value}"]
    call(["docker", "buildx", "imagetools", "create", "--tag", plan.tag, *annotations, *sources])
    return call(["docker", "buildx", "imagetools", "inspect", plan.tag])


def main(
    argv: list[str] | None = None,
    call: Runner = run,
    ask: Callable[[str], str] = input,
    interactive: Callable[[], bool] = sys.stdin.isatty,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True, help="Por ejemplo blandskron/kronllm.")
    parser.add_argument(
        "--latest", action="store_true", help="Mueve latest a este commit, el último de main."
    )
    parser.add_argument("--run", help="Ejecución de CI. Por defecto, la del commit actual.")
    parser.add_argument(
        "--confirm",
        metavar="ETIQUETA",
        help="La etiqueta completa, en vez de escribirla. Solo con autorización del propietario.",
    )
    args = parser.parse_args(argv)
    try:
        if args.confirm is None and not interactive():
            raise Refused("Hace falta una terminal: la publicación se confirma escribiendo.")
        commit = build_image.revision()
        if commit.endswith("-dirty") or commit == "unknown":
            raise Refused("El árbol tiene cambios: se publica solo lo que está en un commit.")
        if not build_image.containerd_store():
            raise Refused("Docker no usa el almacén de containerd: se perdería el SBOM.")
        version = build_image.reference().partition(":")[2]
        if args.latest:
            on_main(commit, call)
        else:
            not_published(f"{args.repository}:{version}", call)
        run_id = ci_run(commit, args.run, call)
        with tempfile.TemporaryDirectory() as folder:
            images = load(run_id, version, commit, Path(folder), call)
        plan = Plan(args.repository, version, commit, run_id, images, args.latest)
        print(plan.describe())
        answer = args.confirm
        if answer is None:
            answer = ask(f"Escribe {plan.tag} para publicar: ")
        if answer.strip() != plan.tag:
            raise Refused("No coincide. No se ha publicado nada.")
        print(publish(plan, call))
    except Refused as reason:
        print(reason, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
