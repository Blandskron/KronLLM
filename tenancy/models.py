import uuid
from typing import ClassVar, Self

from django.db import models
from django.db.models.functions import Lower

from tenancy.scope import ScopedManager


class Organization(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre", max_length=150)
    slug = models.SlugField("identificador", max_length=63, unique=True)
    # La crea la primera migración: la instancia nunca está sin ella.
    is_default = models.BooleanField("por defecto", default=False, editable=False)
    created_at = models.DateTimeField("creada", auto_now_add=True)

    class Meta:
        verbose_name = "organización"
        verbose_name_plural = "organizaciones"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["is_default"],
                condition=models.Q(is_default=True),
                name="organization_single_default",
            ),
            models.CheckConstraint(
                condition=models.Q(slug=Lower("slug")), name="organization_slug_lowercase"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class OrganizationOwned(models.Model):
    """Base de **toda** tabla con datos de un cliente. Su organización nunca es nula."""

    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="%(class)ss"
    )

    objects: ClassVar[ScopedManager[Self]] = ScopedManager()

    class Meta:
        abstract = True


class Project(OrganizationOwned):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre", max_length=150)
    slug = models.SlugField("identificador", max_length=63)
    is_default = models.BooleanField("por defecto", default=False, editable=False)
    created_at = models.DateTimeField("creado", auto_now_add=True)

    class Meta:
        verbose_name = "proyecto"
        verbose_name_plural = "proyectos"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organization", "slug"], name="project_unique_organization_slug"
            ),
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(is_default=True),
                name="project_single_default",
            ),
            models.CheckConstraint(
                condition=models.Q(slug=Lower("slug")), name="project_slug_lowercase"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Lease(models.Model):
    """Quién hace un trabajo único de la instancia, hasta cuándo (T5-01, ADR-16)."""

    name = models.CharField("trabajo", max_length=32, primary_key=True)
    holder = models.CharField("proceso", max_length=64)
    expires_at = models.DateTimeField("caduca")

    class Meta:
        verbose_name = "arrendamiento"
        verbose_name_plural = "arrendamientos"

    def __str__(self) -> str:
        return self.name
