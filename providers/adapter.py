"""Lo que el núcleo necesita de un proveedor. Un adaptador prepara y lee; nunca envía."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from core.net import Request
from core.secret import Secret
from protocol.embeddings import Embed, Embeddings
from protocol.failure import UpstreamFailure
from protocol.model import Call, Lossy, Response
from protocol.reading import Object
from providers.sse import Decoder


@dataclass(frozen=True)
class Target:
    """Adónde va una llamada. Sale de la configuración, nunca de la petición."""

    base_url: str
    model: str
    credential: Secret[str] | None = None


class Adapter(Protocol):
    def chat(self, call: Call, target: Target) -> Lossy[Request]: ...

    def read_chat(self, body: Object) -> Response: ...

    def decoder(self) -> Decoder:
        """Para el streaming. Uno nuevo por respuesta."""
        ...

    def embeddings(self, embed: Embed, target: Target) -> Lossy[Request]: ...

    def read_embeddings(self, body: Object, embed: Embed) -> Embeddings: ...

    def classify(self, status: int, headers: Mapping[str, str], body: bytes) -> UpstreamFailure:
        """Una respuesta que no es un 200. Un 429 no significa siempre lo mismo."""
        ...
