"""Organizaciones y proyectos (T4-02): crearlos, encontrarlos y listarlos."""

import re

from django.db import IntegrityError, transaction

from audit.services import record
from tenancy.models import Organization, Project

SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
MAX_NAME = 150
DEFAULT = "default"


class TenancyError(Exception):
    """Su texto se puede enseñar a quien lo provoca."""


def default_organization() -> Organization:
    return Organization.objects.get(is_default=True)


def default_project(organization: Organization) -> Project:
    return Project.objects.in_organization(organization).get(is_default=True)


def _checked(slug: str, name: str) -> None:
    if not SLUG.fullmatch(slug):
        raise TenancyError(
            "el identificador va en minúsculas, con letras, números y guiones, hasta 63"
        )
    if name != name.strip() or not name.isprintable() or not 0 < len(name) <= MAX_NAME:
        raise TenancyError(f"el nombre lleva entre 1 y {MAX_NAME} caracteres visibles")


def create_organization(slug: str, name: str = "") -> Organization:
    """Con su proyecto por defecto: una clave siempre tiene dónde ir."""
    name = name or slug
    _checked(slug, name)
    try:
        with transaction.atomic():
            organization = Organization.objects.create(name=name, slug=slug)
            Project.objects.create(
                organization=organization, name="Principal", slug=DEFAULT, is_default=True
            )
            record("organization.create", slug, organization_id=organization.pk)
    except IntegrityError:
        raise TenancyError(f"ya hay una organización «{slug}»") from None
    return organization


def create_project(organization: Organization, slug: str, name: str = "") -> Project:
    name = name or slug
    _checked(slug, name)
    try:
        with transaction.atomic():
            project = Project.objects.create(organization=organization, name=name, slug=slug)
            record("project.create", slug, organization_id=organization.pk)
    except IntegrityError:
        raise TenancyError(f"ya hay un proyecto «{slug}» en «{organization.slug}»") from None
    return project


def organization(slug: str | None) -> Organization:
    """Por su identificador; sin él, la de la instalación."""
    if slug is None:
        return default_organization()
    found = Organization.objects.filter(slug=slug).first()
    if found is None:
        raise TenancyError(f"no hay ninguna organización «{slug}»: «kronllm orgs list»")
    return found


def project(organization: Organization, slug: str | None) -> Project:
    if slug is None:
        return default_project(organization)
    found = Project.objects.in_organization(organization).filter(slug=slug).first()
    if found is None:
        raise TenancyError(
            f"no hay ningún proyecto «{slug}» en «{organization.slug}»: «kronllm projects list»"
        )
    return found


def organizations() -> list[Organization]:
    return list(Organization.objects.order_by("-is_default", "slug"))


def projects(organization: Organization) -> list[Project]:
    return list(Project.objects.in_organization(organization).order_by("-is_default", "slug"))
