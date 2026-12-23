"""Ninguna consulta de datos de clientes sin decir de qué organización (ADR-14, A-07)."""

from typing import Any

from django.db import models


class UnscopedQuery(RuntimeError):
    def __init__(self) -> None:
        super().__init__("usa in_organization(...) o, si es correcto, across_organizations()")


class ScopedManager[M: models.Model](models.Manager[M]):
    """``all``, ``filter`` o ``organization.projects`` fallan siempre, no solo en las pruebas.

    La suite enumera los archivos que usan ``across_organizations``.
    """

    def get_queryset(self) -> models.QuerySet[M]:
        raise UnscopedQuery

    def in_organization(self, organization: models.Model) -> models.QuerySet[M]:
        # Con ``None`` o sin guardar, el filtro sería otro del que parece.
        if not self._is_organization(organization):
            raise UnscopedQuery
        return super().get_queryset().filter(organization=organization)

    def across_organizations(self) -> models.QuerySet[M]:
        return super().get_queryset()

    def create(self, **fields: Any) -> M:
        return super().get_queryset().create(**fields)

    def _is_organization(self, value: object) -> bool:
        expected = self.model._meta.get_field("organization").related_model
        return (
            isinstance(expected, type) and isinstance(value, expected) and not value._state.adding
        )
