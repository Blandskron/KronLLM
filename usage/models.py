import uuid
from typing import ClassVar

from django.db import models

from access.models import ApiKey
from catalog.models import PriceVersion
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
    # T4-04: el precio que valía al empezar, y lo que costó con él, en milmillonésimas de su
    # moneda. Cambiar un precio no reescribe el pasado. Sin precio o sin tokens, nulo: no es cero.
    price = models.ForeignKey(
        PriceVersion, on_delete=models.PROTECT, related_name="requests", null=True
    )
    cost = models.BigIntegerField("costo", null=True)
    cost_source = models.CharField(
        "origen del costo",
        max_length=16,
        default="unknown",
        choices=[
            ("calculated", "calculado"),
            ("estimated", "estimado"),
            ("unknown", "desconocido"),
        ],
    )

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


class Budget(OrganizationOwned):
    """Lo que se puede gastar en un mes, de la organización, de un proyecto o de una clave (T4-05).

    Importes en milmillonésimas de ``currency``, enteros: la comparación es exacta en los dos
    motores. ``reserved`` es lo apartado por peticiones en curso.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # «organization», «project:<id>» o «key:<id>». Uno por nivel y moneda.
    scope = models.CharField("nivel", max_length=64)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, related_name="+")
    api_key = models.ForeignKey(ApiKey, on_delete=models.CASCADE, null=True, related_name="+")
    currency = models.CharField("moneda", max_length=3)
    limit = models.BigIntegerField("límite")
    # El primer día del mes que se está contando, en UTC.
    period_start = models.DateField("desde")
    spent = models.BigIntegerField("gastado", default=0)
    reserved = models.BigIntegerField("reservado", default=0)
    # T4-06: porcentajes del límite que avisan por el webhook, una vez al mes cada uno.
    alerts = models.JSONField("avisos", default=list)
    created_at = models.DateTimeField("creado", auto_now_add=True)

    class Meta:
        verbose_name = "presupuesto"
        verbose_name_plural = "presupuestos"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organization", "scope", "currency"], name="budget_one_per_scope"
            ),
            models.CheckConstraint(condition=models.Q(limit__gte=0), name="budget_limit"),
        ]

    def __str__(self) -> str:
        return self.scope


class Reservation(OrganizationOwned):
    """Lo apartado de un presupuesto para una petición en curso. Se liquida al guardarla."""

    id = models.BigAutoField(primary_key=True)
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="reservations")
    request_id = models.UUIDField("petición", db_index=True)
    amount = models.BigIntegerField("importe")
    expires_at = models.DateTimeField("caduca", db_index=True)

    class Meta:
        verbose_name = "reserva"
        verbose_name_plural = "reservas"

    def __str__(self) -> str:
        return str(self.request_id)


class BudgetAlert(OrganizationOwned):
    """Un umbral alcanzado en un mes (T4-06). Uno por presupuesto, mes y umbral: se avisa una vez.

    Se envía después, por el webhook. ``next_at`` reparte el envío entre procesos y espera entre
    intentos.
    """

    id = models.BigAutoField(primary_key=True)
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="+")
    period_start = models.DateField("mes")
    threshold = models.PositiveSmallIntegerField("umbral")
    spent = models.BigIntegerField("gastado")
    created_at = models.DateTimeField("creado", auto_now_add=True)
    next_at = models.DateTimeField("siguiente intento", db_index=True)
    attempts = models.PositiveSmallIntegerField("intentos", default=0)
    sent_at = models.DateTimeField("enviado", null=True)

    class Meta:
        verbose_name = "aviso de consumo"
        verbose_name_plural = "avisos de consumo"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["budget", "period_start", "threshold"], name="alert_once_per_threshold"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.threshold}%"
