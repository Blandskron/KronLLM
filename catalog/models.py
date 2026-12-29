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
    """El nombre que usan las aplicaciones como ``model``. Lleva a un solo destino (T3-01)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre", max_length=63)
    provider = models.ForeignKey(Provider, on_delete=models.PROTECT, related_name="aliases")
    model = models.CharField("modelo", max_length=200)
    # Lo que quien administra declaró que admite (``protocol.capabilities``). Lo que falta, se
    # desconoce.
    capabilities = models.JSONField("capacidades", default=dict, blank=True)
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
