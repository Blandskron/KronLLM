"""Lo que otros módulos preguntan sobre organizaciones y proyectos."""

from tenancy.models import Organization, Project


def default_organization() -> Organization:
    return Organization.objects.get(is_default=True)


def default_project(organization: Organization) -> Project:
    return Project.objects.in_organization(organization).get(is_default=True)
