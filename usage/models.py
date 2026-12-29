import uuid
from typing import ClassVar

from django.db import models

from access.models import ApiKey
from tenancy.models import OrganizationOwned, Project


class RequestRecord(OrganizationOwned):
    """Una petición que llegó a un alias. Sin contenido (ADR-12).

    Alias, proveedor y modelo son los de entonces: cambiar un alias no reescribe el pasado.
    """

    # El ``X-Request-Id``: une la fila con el registro y con lo que anotó la aplicación.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    started_at = models.DateTimeField("empezada")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="requests")
    api_key = models.ForeignKey(ApiKey, on_delete=models.PROTECT, related_name="requests")
    kind = models.CharField("tipo", max_length=16)
    alias = models.CharField("alias", max_length=63)
    provider = models.CharField("proveedor", max_length=63)
    model = models.CharField("modelo", max_length=200)
    stream = models.BooleanField("por partes")
    # Los enviados al proveedor, con reintentos y otros destinos (T3-02). Nulo, de antes de
    # contarlos; cero, si no se llegó a enviar.
    attempts = models.PositiveSmallIntegerField("intentos", null=True)
    status = models.PositiveSmallIntegerField("estado HTTP")
    # El código del error, o vacío si fue bien.
    code = models.CharField("resultado", max_length=50, blank=True)
    duration_ms = models.PositiveBigIntegerField("duración")
    # Hasta que empieza a llegar, solo si es por partes.
    first_ms = models.PositiveBigIntegerField("hasta el primer dato", null=True)
    # Los que informó el proveedor. Nulo es desconocido, no cero.
    input_tokens = models.PositiveBigIntegerField("entrada", null=True)
    cache_read_tokens = models.PositiveBigIntegerField("leídos de caché", null=True)
    cache_write_tokens = models.PositiveBigIntegerField("escritos en caché", null=True)
    output_tokens = models.PositiveBigIntegerField("salida", null=True)
    reasoning_tokens = models.PositiveBigIntegerField("razonamiento", null=True)

    class Meta:
        verbose_name = "petición"
        verbose_name_plural = "peticiones"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["organization", "started_at"], name="request_organization_started"
            ),
        ]

    def __str__(self) -> str:
        return self.id.hex
