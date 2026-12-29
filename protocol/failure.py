"""Por qué falló una llamada, dicho igual para todos los proveedores (ADR-09)."""

from enum import StrEnum

from protocol.reading import ProtocolError


class Kind(StrEnum):
    """De esto depende si se puede repetir: docs/arquitectura.md#qué-se-reintenta."""

    BLOCKED = "blocked"  # la dirección no está permitida; no se envió nada
    NOT_CONNECTED = "not_connected"  # no se envió nada
    RATE_LIMITED = "rate_limited"
    OVERLOADED = "overloaded"
    QUOTA = "quota"  # sin saldo o en su tope de gasto: esperar no lo arregla
    CREDENTIAL = "credential"
    NOT_FOUND = "not_found"  # casi siempre, un modelo que ese proveedor no tiene
    REJECTED = "rejected"  # la petición no le vale: repetirla dará lo mismo
    FORMAT = "format"  # no admite el ``response_format`` pedido: tampoco sirve repetirla
    SERVER = "server"
    UNCERTAIN = "uncertain"  # **pudo cobrarse**


TEXTS = {
    Kind.BLOCKED: "no se permite conectar con el proveedor",
    Kind.NOT_CONNECTED: "no se pudo conectar con el proveedor",
    Kind.RATE_LIMITED: "el proveedor limita las peticiones",
    Kind.OVERLOADED: "el proveedor está saturado",
    Kind.QUOTA: "la cuenta del proveedor no tiene saldo o llegó a su tope",
    Kind.CREDENTIAL: "el proveedor rechaza la credencial",
    Kind.NOT_FOUND: "el proveedor no encuentra el modelo",
    Kind.REJECTED: "el proveedor rechaza la petición",
    Kind.FORMAT: "el modelo no admite ese response_format: el tipo o el esquema",
    Kind.SERVER: "el proveedor falló",
    Kind.UNCERTAIN: "el proveedor no terminó una respuesta válida",
}


class UpstreamFailure(ProtocolError):
    """Su texto es nuestro. El del proveedor puede llevar datos de la cuenta: no se guarda."""

    def __init__(
        self,
        kind: Kind,
        *,
        status: int | None = None,
        code: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(TEXTS[kind])
        self.kind = kind
        self.status = status
        self.code = code  # ya pasado por ``label``
        self.retry_after = retry_after  # segundos que pide esperar
        # KronLLM ya lo intentó otra vez: que la aplicación no repita también (T3-02).
        self.retried = False
