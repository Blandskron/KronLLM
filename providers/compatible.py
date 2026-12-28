"""Adaptador de OpenAI y de todo lo que habla su Chat Completions.

Errores, consultados el 2026-12-27: https://platform.openai.com/docs/guides/error-codes,
https://console.groq.com/docs/errors y
https://github.com/ollama/ollama/blob/main/docs/api/errors.mdx.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from core.net import Request
from core.secret import Secret
from protocol.embeddings import Embed, Embeddings
from protocol.failure import Kind, UpstreamFailure
from protocol.model import Call, Lossy, Response
from protocol.reading import Json, Malformed, Object, label, loads, wire
from providers import chat_completions, embeddings
from providers.adapter import Target
from providers.chat_completions import OPENAI, Dialect, StreamDecoder

KINDS = {
    **dict.fromkeys((401, 403), Kind.CREDENTIAL),
    402: Kind.QUOTA,
    404: Kind.NOT_FOUND,
    **dict.fromkeys((408, 504), Kind.UNCERTAIN),
    429: Kind.RATE_LIMITED,
    # 498 es de Groq: sin sitio en su nivel flexible.
    **dict.fromkeys((498, 503, 529), Kind.OVERLOADED),
}
# Con estos, un 429 no se arregla esperando.
SPENT = re.compile(r"insufficient_quota|credit_balance_exhausted|\w+_(spend|usage)_limit_exceeded")
SECONDS = re.compile(r"\d{1,9}(\.\d{1,9})?")


def headers(credential: Secret[str] | None) -> dict[str, str | Secret[str]]:
    if credential is None:
        return {}
    return {"Authorization": Secret(f"Bearer {credential.reveal()}")}


def _post(target: Target, path: str, body: Lossy[Object]) -> Lossy[Request]:
    sent = {**headers(target.credential), "Content-Type": "application/json"}
    request = Request("POST", f"{target.base_url}{path}", sent, wire(body.value))
    return Lossy(request, body.losses)


@dataclass(frozen=True)
class Compatible:
    dialect: Dialect = OPENAI

    def chat(self, call: Call, target: Target) -> Lossy[Request]:
        body = chat_completions.build_request(call, target.model, self.dialect)
        return _post(target, "/chat/completions", body)

    def read_chat(self, body: Object) -> Response:
        return chat_completions.parse_response(body, self.dialect)

    def decoder(self) -> StreamDecoder:
        return StreamDecoder(self.dialect)

    def embeddings(self, embed: Embed, target: Target) -> Lossy[Request]:
        body = embeddings.build_request(embed, target.model, self.dialect)
        return _post(target, "/embeddings", body)

    def read_embeddings(self, body: Object, embed: Embed) -> Embeddings:
        return embeddings.parse_response(body, embed)

    def classify(self, status: int, headers: Mapping[str, str], body: bytes) -> UpstreamFailure:
        error = _error(body)
        names = [label(value) for name in ("code", "type") if (value := error.get(name))]
        kind = KINDS.get(status, _unlisted(status))
        if kind is Kind.RATE_LIMITED and any(SPENT.fullmatch(name) for name in names):
            kind = Kind.QUOTA
        if kind is Kind.REJECTED and _blames_format(error):
            kind = Kind.FORMAT
        asked = headers.get("retry-after", "")
        return UpstreamFailure(
            kind,
            status=status,
            code=names[0] if names else None,
            retry_after=float(asked) if SECONDS.fullmatch(asked) else None,
        )


def _unlisted(status: int) -> Kind:
    if status < 400:
        return Kind.UNCERTAIN  # aceptó la petición, pero no es la respuesta que se espera
    return Kind.SERVER if status >= 500 else Kind.REJECTED


def _error(body: bytes) -> Object:
    """El error, que Ollama puede dar solo como texto. Su mensaje se mira, pero no se guarda."""
    try:
        answer = loads(body, "error")
    except Malformed:
        return {}
    failure: Json = answer.get("error") if isinstance(answer, dict) else None
    return failure if isinstance(failure, dict) else {"message": failure}


def _blames_format(error: Object) -> bool:
    """Si culpa a ``response_format``. Manda ``param``; el mensaje, solo si no lo dice."""
    blamed = error.get("param") or error.get("message")
    return isinstance(blamed, str) and "response_format" in blamed
