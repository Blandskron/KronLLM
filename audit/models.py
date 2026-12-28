import uuid
from typing import Any, NoReturn

from django.db import models


class AppendOnly(RuntimeError):
    def __init__(self) -> None:
        super().__init__("un hecho de la auditoría no se cambia ni se borra")


class AuditEventQuerySet(models.QuerySet["AuditEvent"]):
    def _refuse(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise AppendOnly

    update = delete = bulk_create = bulk_update = update_or_create = _refuse
    aupdate = adelete = abulk_create = abulk_update = aupdate_or_create = _refuse


class AuditEvent(models.Model):
    """Un cambio administrativo (A-18). Se escribe con ``audit.services.record``.

    Guarda identificadores, no claves foráneas: sobrevive a lo que describe.
    """

    # UUIDv7: su orden es el de llegada.
    id = models.UUIDField(primary_key=True, default=uuid.uuid7, editable=False)
    created_at = models.DateTimeField("fecha", auto_now_add=True)
    actor = models.CharField("quién", max_length=16)
    action = models.CharField("qué", max_length=50)
    # Nula si es de toda la instancia, como la clave maestra.
    organization_id = models.UUIDField("organización", null=True)
    target = models.CharField("sobre qué", max_length=100, blank=True)
    details = models.JSONField("detalles", default=dict)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        verbose_name = "hecho de la auditoría"
        verbose_name_plural = "auditoría"

    def __str__(self) -> str:
        return self.action

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise AppendOnly
        # Sin esto, un identificador que ya existe cambiaría su fila.
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise AppendOnly
