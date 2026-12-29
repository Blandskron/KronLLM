"""Cada fallo, con la forma de OpenAI y un código propio y estable.

Los SDK de OpenAI repiten por su cuenta un 408, un 409, un 429 y cualquier 5xx. Si la petición pudo
cobrarse, repetirla no arregla nada o KronLLM ya la repitió, se les pide que no lo hagan con
``x-should-retry``.
"""

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from fastapi.responses import Response

from core.logs import place
from gateway.attempt import CannotExpress
from gateway.chat_completions import Unsupported
from protocol.failure import Kind, UpstreamFailure
from protocol.reading import Malformed, Object, wire
from tenancy.live import Unavailable

log = logging.getLogger("kronllm")
NO_RETRY = {"x-should-retry": "false"}


@dataclass(frozen=True)
class Upstream:
    status: int
    code: str
    # Seguro que no se cobró, y dentro de un momento puede ir bien.
    again: bool = False
    param: str | None = None


UPSTREAM = {
    Kind.BLOCKED: Upstream(502, "provider_blocked"),
    Kind.NOT_CONNECTED: Upstream(503, "provider_unreachable", again=True),
    Kind.RATE_LIMITED: Upstream(429, "provider_rate_limited", again=True),
    Kind.OVERLOADED: Upstream(503, "provider_overloaded", again=True),
    Kind.QUOTA: Upstream(502, "provider_quota"),
    Kind.CREDENTIAL: Upstream(502, "provider_credential"),
    Kind.NOT_FOUND: Upstream(502, "provider_model_not_found"),
    Kind.REJECTED: Upstream(400, "provider_rejected"),
    Kind.FORMAT: Upstream(400, "unsupported_capability", param="response_format"),
    Kind.SERVER: Upstream(502, "provider_failed"),
    Kind.UNCERTAIN: Upstream(502, "provider_interrupted"),
}


@dataclass(eq=False)
class ApiError(Exception):
    status: int
    code: str
    message: str
    param: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)

    def body(self) -> Object:
        kind = "invalid_request_error" if self.status < 500 else "api_error"
        if self.status == 429:
            kind = "rate_limit_error"
        error: Object = {"message": self.message, "type": kind, "param": self.param}
        return {"error": {**error, "code": self.code}}

    def response(self) -> Response:
        headers = dict(self.headers)
        return Response(wire(self.body()), self.status, headers, "application/json")


def describe(error: Exception) -> ApiError:
    match error:
        case ApiError():
            return error
        case Unsupported(param=param):
            return ApiError(400, "unsupported_parameter", str(error), param)
        case Malformed(where=where):
            return ApiError(400, "invalid_request", str(error), where)
        case CannotExpress():
            return ApiError(400, "unsupported_capability", str(error))
        case UpstreamFailure():
            return _upstream(error)
        case Unavailable():
            return ApiError(503, "unavailable", "KronLLM no puede leer su configuración")
    # Solo el tipo y el sitio: el mensaje podría llevar contenido.
    log.error("fallo interno: %s en %s", type(error).__name__, place(error))
    return ApiError(500, "internal_error", "KronLLM falló", headers=NO_RETRY)


def _upstream(error: UpstreamFailure) -> ApiError:
    known = UPSTREAM[error.kind]
    # Si KronLLM ya repitió, que el SDK no lo haga también: cada intento llega al proveedor.
    headers = {} if known.again and not error.retried else dict(NO_RETRY)
    if known.again and error.retry_after is not None:
        headers["retry-after"] = str(math.ceil(error.retry_after))
    # Su código solo lleva letras y guiones bajos, y ayuda: «context_length_exceeded».
    detail = f" ({error.code})" if error.code not in {None, "desconocido"} else ""
    return ApiError(known.status, known.code, f"{error}{detail}", known.param, headers)
