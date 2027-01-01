"""KronDesignSystem 0.2.1, copiado aquí con su suma (ADR-17): sin CDN, Node ni npm en la imagen.

Comprobado el 2026-12-30: el paquete de npm (``sha512-84nRYHZY…``, el que dice el registro) y el
ZIP de la versión en GitHub traen estos archivos idénticos. Para cambiar de versión, cópialos de
nuevo, compara las dos fuentes y cambia aquí las sumas: la prueba no deja servir otra cosa.
"""

import hashlib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

VERSION = "0.2.1"
ROOT = Path(__file__).parent / "static" / "kds" / VERSION


@dataclass(frozen=True)
class Asset:
    path: str
    content_type: str
    sha256: str


ASSETS = {
    asset.path: asset
    for asset in (
        Asset(
            "core.css",
            "text/css; charset=utf-8",
            "28b960188f0c54d2679e0c49772688c60a11b0d1dc0120798c5c87161073fb17",
        ),
        Asset(
            "blandskron.css",
            "text/css; charset=utf-8",
            "4bfa518c064682f4abdc6a36f55058caead3de613b102d4f2bd68f2aa17b9b2a",
        ),
        Asset(
            "assets/inter.woff2",
            "font/woff2",
            "7607354f1c7c3affaa83d5efbc70b35528d5f4a9d2976f5537c21a5ffc9caa90",
        ),
        Asset(
            "assets/jetbrains-mono.woff2",
            "font/woff2",
            "18be452724bfdc236c074ca94a249a7f41a86752c7d04ab258ce9ed5651f6a7e",
        ),
    )
}


@cache
def read(path: str) -> bytes | None:
    """El archivo, si es uno de la lista y su suma coincide. Cualquier otro nombre, ``None``."""
    if (asset := ASSETS.get(path)) is None:
        return None
    data = (ROOT / asset.path).read_bytes()
    if hashlib.sha256(data).hexdigest() != asset.sha256:
        raise RuntimeError(f"KronDesignSystem {VERSION}: {asset.path} no es el copiado")
    return data
