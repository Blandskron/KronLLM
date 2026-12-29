import uuid
from typing import ClassVar

from django.db import models
from django.db.models.functions import Lower

from core.boundary import Boundary
from tenancy.models import OrganizationOwned


class Provider(OrganizationOwned):
    """A quién se llama. La dirección la fija quien administra, nunca una petición (A-05)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre", max_length=63)
    # Uno de ``providers.profiles``. Sin lista en la base: añadir un proveedor no la cambia.
    kind = models.CharField("tipo", max_length=63)
    base_url = models.CharField("dirección", max_length=500)
    # Lo declara quien administra (ADR-10). Sin decirlo, externo: lo que no sabe si sale, sale.
    boundary = models.CharField(
        "frontera",
        max_length=8,
        choices=[(b.value, b.value) for b in Boundary],
        default=Boundary.EXTERNAL.value,
    )
    created_at = models.DateTimeField("creado", auto_now_add=True)

    class Meta:
        verbose_name = "proveedor"
        verbose_name_plural = "proveedores"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="provider_unique_organization_name"
            ),
            models.CheckConstraint(
                condition=models.Q(name=Lower("name")), name="provider_name_lowercase"
            ),
            models.CheckConstraint(
                condition=models.Q(boundary__in=[b.value for b in Boundary]),
                name="provider_boundary_known",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Credential(OrganizationOwned):
    """Cifrada (ADR-13). Se sustituye; solo la abre ``catalog.services`` para usarla."""

    provider = models.OneToOneField(
        Provider, primary_key=True, on_delete=models.CASCADE, related_name="credential"
    )
    sealed = models.TextField(editable=False)
    updated_at = models.DateTimeField("cambiada", auto_now=True)

    class Meta:
        verbose_name = "credencial"
        verbose_name_plural = "credenciales"

    def __str__(self) -> str:
        return "credencial"


class Alias(OrganizationOwned):
    """El nombre que usan las aplicaciones como ``model``. Lleva a los destinos de una revisión.

    Publicar crea una revisión, y volver atrás es elegir otra: las anteriores no se borran.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre", max_length=63)
    # La revisión que se usa ahora.
    revision = models.PositiveIntegerField("revisión", default=1)
    created_at = models.DateTimeField("creado", auto_now_add=True)

    class Meta:
        verbose_name = "alias"
        verbose_name_plural = "alias"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="alias_unique_organization_name"
            ),
            models.CheckConstraint(
                condition=models.Q(name=Lower("name")), name="alias_name_lowercase"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Revision(OrganizationOwned):
    """Una versión de adónde lleva un alias. No cambia: otra versión es otra revisión."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    alias = models.ForeignKey(Alias, on_delete=models.CASCADE, related_name="revisions")
    number = models.PositiveIntegerField("número")
    # ADR-10: si mezcla destinos locales y externos, alguien lo declaró.
    allow_external = models.BooleanField("puede salir", default=False)
    # ADR-09: repetir en otro destino lo que pudo cobrarse. Solo si alguien lo declara.
    retry_uncertain = models.BooleanField("repite lo dudoso", default=False)
    created_at = models.DateTimeField("creada", auto_now_add=True)

    class Meta:
        verbose_name = "revisión"
        verbose_name_plural = "revisiones"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["alias", "number"], name="revision_unique_number"),
        ]

    def __str__(self) -> str:
        return f"{self.alias_id} #{self.number}"


class Destination(OrganizationOwned):
    """Un modelo de un proveedor. Primero los de menor ``priority``; entre iguales, por peso."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.ForeignKey(Revision, on_delete=models.CASCADE, related_name="destinations")
    provider = models.ForeignKey(Provider, on_delete=models.PROTECT, related_name="destinations")
    model = models.CharField("modelo", max_length=200)
    priority = models.PositiveSmallIntegerField("prioridad", default=1)
    weight = models.PositiveSmallIntegerField("peso", default=1)
    # T3-04: peticiones por minuto y a la vez que se le envían. Nulo es sin límite.
    per_minute = models.PositiveIntegerField("por minuto", null=True)
    at_once = models.PositiveIntegerField("a la vez", null=True)
    # Lo que quien administra declaró que admite (``providers.capabilities``). Lo que falta, se
    # desconoce.
    capabilities = models.JSONField("capacidades", default=dict, blank=True)

    class Meta:
        verbose_name = "destino"
        verbose_name_plural = "destinos"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["revision", "provider", "model"], name="destination_unique_target"
            ),
            models.CheckConstraint(
                condition=models.Q(priority__gte=1), name="destination_priority"
            ),
            models.CheckConstraint(condition=models.Q(weight__gte=1), name="destination_weight"),
        ]

    def __str__(self) -> str:
        return self.model
