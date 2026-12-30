"""Pone en Docker Hub la descripción y la ficha de ``docs/dockerhub.md``.

Uso: ``python deploy/update_dockerhub.py [--repository blandskron/kronllm] [--check]``

Lee ``DOCKERHUB_USERNAME`` y ``DOCKERHUB_TOKEN``, un token personal con el permiso «Read, Write,
Delete»: es el único que deja gestionar el repositorio, y con «Read & Write», que basta para subir
imágenes, la ficha da 403. ``--check`` solo comprueba los límites, sin red ni token. Lo ejecuta el
flujo ``dockerhub.yml``, aparte del que publica las imágenes.

La API oficial documenta cómo iniciar la sesión y leer el repositorio, pero no cómo cambiar la
ficha. Docker Hub lo admite con ``PATCH`` en esa misma dirección, comprobado el 2026-12-24.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

PAGE = Path(__file__).resolve().parent.parent / "docs" / "dockerhub.md"
SUMMARY = "Open-source, self-hosted LLM gateway: one OpenAI-compatible API for every model."
API = "https://hub.docker.com/v2"
# En bytes, los de Docker Hub.
SUMMARY_LIMIT, PAGE_LIMIT = 100, 25_000

# Lo que se copia de una respuesta, como mucho.
REASON_LIMIT = 200
HINTS = {
    ("POST", 401): "El usuario o el token no valen: puede haber caducado o estar revocado.",
    ("PATCH", 401): "Docker Hub no reconoce la sesión que acaba de abrir. Repite el flujo.",
    ("PATCH", 403): (
        "La sesión se abrió, pero el token no puede cambiar la ficha. En Docker Hub, Account "
        "settings > Personal access tokens, dale «Read, Write, Delete»; «Read & Write» solo "
        "sirve para las imágenes. Si creas otro, guárdalo en DOCKERHUB_TOKEN, en el entorno "
        "docker-hub de GitHub, y repite el flujo."
    ),
    ("PATCH", 404): "El repositorio no existe o el token no llega a él.",
}

type Send = Callable[[str, str, dict[str, str], str], dict[str, Any]]


class Refused(Exception):
    """No consta que haya cambiado nada. El mensaje dice por qué, sin el token."""


def send(method: str, url: str, body: dict[str, str], token: str) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(  # noqa: S310
        url, json.dumps(body).encode(), headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            found = json.load(response)
    except urllib.error.HTTPError as error:
        said = _reason(error, [token, *body.values()])
        hint = HINTS.get((method, error.code), "")
        if error.code == 429 or error.code >= 500:
            hint = "Es pasajero: repite el flujo más tarde."
        text = f"Docker Hub respondió {error.code} a {method} {url}{said}. {hint}"
        raise Refused(text.strip()) from None
    except ValueError:
        raise Refused(f"Docker Hub no respondió con JSON a {method} {url}.") from None
    except OSError as error:
        # También ``URLError`` y el tiempo agotado.
        reason = getattr(error, "reason", error)
        raise Refused(f"No se pudo llegar a Docker Hub: {reason}.") from None
    return found if isinstance(found, dict) else {}


def _reason(error: urllib.error.HTTPError, sent: list[str]) -> str:
    """Lo que dice Docker Hub, en una línea y sin nada de lo que se le envió."""
    try:
        with error:
            found = json.loads(error.read(10_000))
    except OSError, ValueError:
        return ""
    if not isinstance(found, dict):
        return ""
    text = next((v for k in ("message", "detail") if isinstance(v := found.get(k), str)), "")
    for value in filter(None, sent):
        text = text.replace(value, "***")
    text = " ".join(text.split())[:REASON_LIMIT]
    return f": «{text}»" if text else ""


def read() -> str:
    page = PAGE.read_text(encoding="utf-8")
    for name, text, limit in (("descripción", SUMMARY, SUMMARY_LIMIT), ("ficha", page, PAGE_LIMIT)):
        if (size := len(text.encode())) > limit:
            raise Refused(f"La {name} ocupa {size} bytes y Docker Hub admite {limit}.")
    return page


def main(argv: list[str] | None = None, call: Send = send) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", default="blandskron/kronllm")
    parser.add_argument("--check", action="store_true", help="Solo comprueba los límites.")
    args = parser.parse_args(argv)
    try:
        page = read()
        if args.check:
            print("La descripción y la ficha caben en Docker Hub.")
            return 0
        user, secret = (os.environ.get(f"DOCKERHUB_{name}", "") for name in ("USERNAME", "TOKEN"))
        if not user or not secret:
            raise Refused("Faltan DOCKERHUB_USERNAME y DOCKERHUB_TOKEN.")
        signed = call("POST", f"{API}/auth/token", {"identifier": user, "secret": secret}, "")
        session = signed.get("access_token")
        if not isinstance(session, str) or not session:
            raise Refused("Docker Hub no devolvió una sesión al entrar.")
        print(f"Sesión abierta en Docker Hub como {user}.", flush=True)
        body = {"description": SUMMARY, "full_description": page}
        call("PATCH", f"{API}/repositories/{args.repository}/", body, session)
    except Refused as reason:
        # GitHub lo muestra en el resumen de la ejecución.
        mark = "::error title=Ficha de Docker Hub::" if os.environ.get("GITHUB_ACTIONS") else ""
        print(f"{mark}{reason} No afecta a las imágenes.", file=sys.stderr)
        return 1
    print(f"Ficha actualizada: https://hub.docker.com/r/{args.repository}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
