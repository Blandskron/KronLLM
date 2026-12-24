from typing import ClassVar

from django.db import models


class Installation(models.Model):
    """Fila única, creada por la primera migración. Dice si la instancia ya tiene dueño."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    completed_at = models.DateTimeField("terminada", null=True, editable=False)
    # Huella del código vigente. El código no se guarda ni se puede volver a enseñar.
    code_hash = models.CharField(max_length=64, blank=True, editable=False)
    code_expires_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        verbose_name = "instalación"
        verbose_name_plural = "instalación"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=models.Q(id=1), name="installation_single_row"),
            models.CheckConstraint(
                condition=models.Q(completed_at__isnull=True) | models.Q(code_hash=""),
                name="installation_completed_without_code",
            ),
        ]

    def __str__(self) -> str:
        return "terminada" if self.completed_at else "pendiente"
