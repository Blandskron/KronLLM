"""Mínimos de la organización que un proyecto solo puede endurecer (T4-07; A-21).

Se aplican a cada clave al leerlas: ``Caller`` ya lleva lo que vale para su proyecto.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

from django.db import transaction

from access.models import Policy
from access.services import AccessError
from audit.services import record
from tenancy.models import Organization, Project

TARGET = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}/[\x21-\x7e]{1,200}")
MAX_OUTPUT = 10_000_000


@dataclass(frozen=True)
class Rules:
    """Lo que vale: ``None`` es sin restricción."""

    allowed: frozenset[str] | None = None
    local_only: bool = False
    max_output_tokens: int | None = None

    def harder(self, other: Rules) -> Rules:
        """Las dos a la vez: solo se endurece."""
        if self.allowed is None or other.allowed is None:
            allowed = self.allowed if other.allowed is None else other.allowed
        else:
            allowed = self.allowed & other.allowed
        caps = [cap for cap in (self.max_output_tokens, other.max_output_tokens) if cap]
        return Rules(allowed, self.local_only or other.local_only, min(caps) if caps else None)


def _rules(row: Policy | None) -> Rules:
    if row is None:
        return Rules()
    allowed = None if row.allowed is None else frozenset(row.allowed)
    return Rules(allowed, row.local_only, row.max_output_tokens)


def rules(organization: Organization, project: Project | None = None) -> Rules:
    rows = Policy.objects.in_organization(organization)
    found = _rules(rows.filter(project=None).first())
    if project is not None:
        found = found.harder(_rules(rows.filter(project=project).first()))
    return found


def set_policy(
    organization: Organization,
    *,
    project: Project | None = None,
    allowed: Collection[str] | None = None,
    local_only: bool = False,
    max_output_tokens: int | None = None,
) -> Policy:
    """Sustituye los mínimos de la organización, o los de un proyecto, que no pueden aflojarlos."""
    if allowed is not None:
        if not allowed:
            raise AccessError("una lista de modelos necesita al menos uno")
        if wrong := [item for item in allowed if not TARGET.fullmatch(item)]:
            raise AccessError(f"cada modelo va como proveedor/modelo; no vale «{wrong[0][:40]}»")
    if max_output_tokens is not None and not 0 < max_output_tokens <= MAX_OUTPUT:
        raise AccessError(f"la salida máxima va de 1 a {MAX_OUTPUT} tokens")
    wanted = Rules(None if allowed is None else frozenset(allowed), local_only, max_output_tokens)
    if project is not None:
        # Lo que el proyecto no dice lo hereda; lo que dice no puede aflojar.
        above = rules(organization)
        wider = wanted.allowed is not None and above.allowed is not None
        if wider and not wanted.allowed <= above.allowed:  # type: ignore[operator]
            raise AccessError("un proyecto solo puede permitir modelos que permita la organización")
        cap = above.max_output_tokens
        if cap is not None and max_output_tokens is not None and max_output_tokens > cap:
            raise AccessError(f"la organización limita la salida a {cap}: el proyecto, a menos")
    with transaction.atomic():
        row, _ = Policy.objects.in_organization(organization).update_or_create(
            project=project,
            defaults={
                "organization": organization,
                "allowed": None if allowed is None else sorted(set(allowed)),
                "local_only": local_only,
                "max_output_tokens": max_output_tokens,
            },
        )
        record(
            "policy.set",
            "organization" if project is None else f"project:{project.slug}",
            organization_id=organization.pk,
            allowed=row.allowed,
            local_only=int(local_only),
            max_output_tokens=max_output_tokens,
        )
    return row


def clear_policy(organization: Organization, project: Project | None = None) -> None:
    with transaction.atomic():
        Policy.objects.in_organization(organization).filter(project=project).delete()
        record(
            "policy.clear",
            "organization" if project is None else f"project:{project.slug}",
            organization_id=organization.pk,
        )


def all_rules() -> dict[tuple[object, object], Rules]:
    """De todas, para leer las claves. La de un proyecto lleva ya la de su organización."""
    rows = list(Policy.objects.across_organizations())
    above = {row.organization_id: _rules(row) for row in rows if row.project_id is None}
    found: dict[tuple[object, object], Rules] = {(org, None): rule for org, rule in above.items()}
    for row in rows:
        if row.project_id is not None:
            base = above.get(row.organization_id, Rules())
            found[(row.organization_id, row.project_id)] = base.harder(_rules(row))
    return found
