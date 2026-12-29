"""Adaptador de Anthropic: su API Messages, versión ``2026-10-21``. La traducción está en
``providers.messages``; aquí, la petición, sus cabeceras y sus errores.

Consultado el 2026-12-29 en su documentación oficial; sin probar todavía con una cuenta (P-04):

- https://platform.claude.com/docs/en/api/overview: ``Authorization: Bearer`` con la clave de
  API (``x-api-key`` queda como alternativa antigua) y ``anthropic-version``, obligatoria.
- https://platform.claude.com/docs/en/api/migration-2026-10-21: con esta versión, ``temperature``,
  ``top_p`` y ``top_k`` dan 400, así que no se envían.
- https://platform.claude.com/docs/en/api/errors: los estados y tipos de error.
- https://platform.claude.com/docs/en/api/models/list: ``GET /v1/models``, de 20 en 20 salvo
  que se pidan hasta 1000.
- https://platform.claude.com/docs/en/build-with-claude/streaming: eventos y consumo acumulado.

No tiene embeddings: pedirlos es un 400 antes de enviar nada.
"""

import re
from collections.abc import Mapping

from core.net import Request
from protocol.embeddings import Embed, Embeddings
from protocol.failure import Kind, UpstreamFailure
from protocol.model import Call, Effect, Losses, Lossy, Response
from protocol.reading import Json, Malformed, Object, label, loads, wire
from providers import messages
from providers.adapter import Target
from providers.compatible import SECONDS, headers

VERSION = "2026-10-21"
HEADERS = {"anthropic-version": VERSION}
# Es obligatorio en este protocolo. Mientras el catálogo no sepa el de cada modelo (T2-09), si la
# aplicación no lo pide, este.
DEFAULT_MAX_TOKENS = 4096
KINDS = {
    401: Kind.CREDENTIAL,
    403: Kind.CREDENTIAL,
    402: Kind.QUOTA,
    404: Kind.NOT_FOUND,
    429: Kind.RATE_LIMITED,
    504: Kind.UNCERTAIN,
    529: Kind.OVERLOADED,
}
# Un tope de gasto: esperar no lo arregla. Llega en ``error.details.error_code``.
SPENT = re.compile(r"\w*spend_limit\w*|\w*credit\w*")


class Messages:
    def chat(self, call: Call, target: Target) -> Lossy[Request]:
        body = messages.build_request(call, target.model, default_max_tokens=DEFAULT_MAX_TOKENS)
        sent = {**headers(target.credential), **HEADERS, "Content-Type": "application/json"}
        request = Request("POST", f"{target.base_url}/messages", sent, wire(body.value))
        return Lossy(request, body.losses)

    def read_chat(self, body: Object) -> Response:
        return messages.parse_response(body)

    def decoder(self) -> messages.StreamDecoder:
        return messages.StreamDecoder()

    def embeddings(self, embed: Embed, target: Target) -> Lossy[Request]:
        """No los tiene. La pérdida impide enviarla: nunca sale."""
        losses = Losses()
        losses.add("embeddings", Effect.CONTRACT)
        return Lossy(Request("POST", f"{target.base_url}/embeddings", {}), tuple(losses))

    def read_embeddings(self, body: Object, embed: Embed) -> Embeddings:
        raise Malformed("response", "una respuesta de embeddings, que Anthropic no tiene")

    def classify(self, status: int, headers: Mapping[str, str], body: bytes) -> UpstreamFailure:
        error = _error(body)
        name = label(error["type"]) if isinstance(error.get("type"), str) else None
        details = error.get("details")
        spent = details.get("error_code") if isinstance(details, dict) else None
        kind = KINDS.get(status, Kind.SERVER if status >= 500 else Kind.REJECTED)
        if status < 400:
            kind = Kind.UNCERTAIN  # aceptó la petición, pero no es la respuesta que se espera
        if isinstance(spent, str) and SPENT.fullmatch(spent):
            kind = Kind.QUOTA
        message = error.get("message")
        if kind is Kind.REJECTED and isinstance(message, str) and "output_config" in message:
            kind = Kind.FORMAT
        asked = headers.get("retry-after", "")
        return UpstreamFailure(
            kind,
            status=status,
            code=name,
            retry_after=float(asked) if SECONDS.fullmatch(asked) else None,
        )


def _error(body: bytes) -> Object:
    """``{"type": "error", "error": {"type": …, "message": …}}``. Se mira, no se guarda."""
    try:
        answer = loads(body, "error")
    except Malformed:
        return {}
    failure: Json = answer.get("error") if isinstance(answer, dict) else None
    return failure if isinstance(failure, dict) else {}
