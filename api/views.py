"""La API de administración (T4-08): lo mismo que la consola, por programa, y la auditoría con
filtros y exportación.

Entra con el token de administración de una persona (``Authorization: Bearer klat_…``), nunca
con una clave de aplicación ni con la sesión de la consola (ADR-07): sin cookies no hay CSRF que
temer. Pregunta a la misma decisión de permiso que la consola, y cada cambio pasa por los mismos
servicios, con ``api`` y la cuenta en la auditoría. Nada secreto vuelve: una credencial nunca, y
una clave de API solo en la respuesta que la crea.
"""

import csv
import io
import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime
from functools import wraps
from typing import Any
from uuid import UUID

from django.contrib.auth.decorators import login_not_required
from django.db.models import QuerySet
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    JsonResponse,
    StreamingHttpResponse,
)
from django.views.decorators.csrf import csrf_exempt

from access.keys import create_key, list_keys, revoke_key
from access.members import allowed, permissions
from access.models import ApiKey, User
from access.permissions import Permission
from access.services import AccessError
from access.tokens import authenticate
from audit.models import AuditEvent
from audit.services import Actor, acting
from catalog.connection import check_connection
from catalog.models import Alias, Provider
from catalog.services import CatalogError, published, save_alias, save_provider
from core.boundary import Boundary
from core.secret import Secret
from tenancy.models import Organization
from usage.services import By, UsageError, totals

NO_STORE = "no-store"
PAGE = 100
MAX_PAGE = 1000
MAX_DAYS = 366
# Una celda que empieza así es una fórmula para una hoja de cálculo.
FORMULA = ("=", "+", "-", "@", "\t", "\r")
COLUMNS = ("id", "created_at", "actor", "action", "organization_id", "target", "details")

type View = Callable[..., HttpResponseBase]


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def _error(status: int, code: str, message: str) -> JsonResponse:
    body = {"error": {"code": code, "message": message}}
    response = JsonResponse(body, status=status, headers={"Cache-Control": NO_STORE})
    if status == 401:
        response["WWW-Authenticate"] = 'Bearer realm="kronllm-admin"'
    return response


def _json(body: object, status: int = 200) -> JsonResponse:
    return JsonResponse(body, status=status, safe=False, headers={"Cache-Control": NO_STORE})


def endpoint(*methods: str) -> Callable[[View], View]:
    """Solo con un token de administración válido; la sesión de la consola no sirve aquí."""

    def decorate(view: View) -> View:
        @csrf_exempt
        @login_not_required
        @wraps(view)
        def answered(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
            if request.method not in methods:
                response = _error(405, "method_not_allowed", "método no admitido en esta ruta")
                response["Allow"] = ", ".join(methods)
                return response
            scheme, _, token = request.headers.get("Authorization", "").partition(" ")
            user = authenticate(token.strip()) if scheme.lower() == "bearer" else None
            if user is None:
                return _error(401, "invalid_admin_token", "falta un token de administración válido")
            request.person = user  # type: ignore[attr-defined]
            try:
                with acting(Actor.API, str(user.pk)):
                    return view(request, *args, **kwargs)
            except Problem as problem:
                return _error(problem.status, problem.code, str(problem))

        return answered

    return decorate


def _person(request: HttpRequest) -> User:
    person: User = request.person  # type: ignore[attr-defined]
    return person


def _organization(request: HttpRequest, slug: str, permission: Permission) -> Organization:
    """Una organización que no se puede ver no existe: 404, igual que una que no existe."""
    person = _person(request)
    found = Organization.objects.filter(slug=slug).first()
    if found is None or not allowed(person, Permission.READ, found):
        raise Problem(404, "not_found", "no hay ninguna organización con ese identificador")
    if not allowed(person, permission, found):
        raise Problem(403, "forbidden", "no tienes permiso para eso")
    return found


def _body(request: HttpRequest) -> Mapping[str, Any]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError, UnicodeDecodeError:
        raise Problem(400, "invalid_json", "el cuerpo no es JSON") from None
    if not isinstance(body, dict):
        raise Problem(400, "invalid_json", "el cuerpo es un objeto JSON")
    return body


def _text(body: Mapping[str, Any], name: str, *, required: bool = True) -> str | None:
    value = body.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise Problem(400, "invalid_field", f"«{name}» es un texto obligatorio")
    return value


def _when(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


# --- Organizaciones


@endpoint("GET")
def organizations(request: HttpRequest) -> HttpResponse:
    """Las que la persona puede ver, con lo que puede en cada una."""
    person = _person(request)
    found = []
    for organization in Organization.objects.order_by("slug"):
        mine = permissions(person, organization)
        if Permission.READ in mine:
            found.append(
                {
                    "slug": organization.slug,
                    "name": organization.name,
                    "default": organization.is_default,
                    "permissions": sorted(p.value for p in mine if p != Permission.PLATFORM),
                }
            )
    return _json({"organizations": found})


# --- Proveedores


def _provider(row: Provider) -> dict[str, object]:
    return {
        "name": row.name,
        "kind": row.kind,
        "base_url": row.base_url,
        "boundary": row.boundary,
        "created_at": _when(row.created_at),
    }


@endpoint("GET")
def providers(request: HttpRequest, slug: str) -> HttpResponse:
    organization = _organization(request, slug, Permission.READ)
    rows = Provider.objects.in_organization(organization).order_by("name")
    return _json({"providers": [_provider(row) for row in rows]})


@endpoint("PUT")
def provider(request: HttpRequest, slug: str, name: str) -> HttpResponse:
    """Lo crea o lo cambia. Sin ``credential`` conserva la que tenga, si no cambia de dirección."""
    organization = _organization(request, slug, Permission.PROVIDERS)
    body = _body(request)
    credential = _text(body, "credential", required=False)
    try:
        row = save_provider(
            organization,
            name,
            _text(body, "kind") or "",
            base_url=_text(body, "base_url", required=False),
            credential=Secret(credential) if credential else None,
            boundary=_text(body, "boundary", required=False) or Boundary.EXTERNAL,
        )
    except CatalogError as problem:
        raise Problem(400, "invalid_provider", str(problem)) from None
    return _json(_provider(row))


@endpoint("POST")
def check(request: HttpRequest, slug: str, name: str) -> HttpResponse:
    """Pide la lista de modelos al proveedor, que no cuesta. Solo porque alguien lo pide."""
    organization = _organization(request, slug, Permission.PROVIDERS)
    if not Provider.objects.in_organization(organization).filter(name=name).exists():
        raise Problem(404, "not_found", "no hay ningún proveedor con ese nombre")
    try:
        found = check_connection(organization, name)
    except CatalogError as problem:
        raise Problem(400, "invalid_provider", str(problem)) from None
    return _json({"outcome": found.outcome.value, "detail": found.detail})


# --- Alias


def _alias(row: Alias) -> dict[str, object]:
    return {
        "name": row.name,
        "revision": row.revision,
        "destinations": [
            {
                "provider": destination.provider.name,
                "model": destination.model,
                "priority": destination.priority,
                "weight": destination.weight,
            }
            for destination in published(row)
        ],
    }


@endpoint("GET")
def aliases(request: HttpRequest, slug: str) -> HttpResponse:
    organization = _organization(request, slug, Permission.READ)
    rows = Alias.objects.in_organization(organization).order_by("name")
    return _json({"aliases": [_alias(row) for row in rows]})


@endpoint("PUT")
def alias(request: HttpRequest, slug: str, name: str) -> HttpResponse:
    """Lo crea o publica otra revisión con un destino. Varios, en ``kronllm.toml``."""
    organization = _organization(request, slug, Permission.ALIASES)
    body = _body(request)
    try:
        row = save_alias(
            organization,
            name,
            provider=_text(body, "provider"),
            model=(_text(body, "model") or "").strip(),
        )
    except CatalogError as problem:
        raise Problem(400, "invalid_alias", str(problem)) from None
    return _json(_alias(row))


# --- Claves


def _key(row: ApiKey) -> dict[str, object]:
    return {
        "identifier": str(row),
        "name": row.name,
        "project": row.project.slug,
        "state": {"activa": "active", "caducada": "expired"}.get(row.state, "revoked"),
        "created_at": _when(row.created_at),
        "expires_at": _when(row.expires_at),
        "revoked_at": _when(row.revoked_at),
    }


@endpoint("GET", "POST")
def keys(request: HttpRequest, slug: str) -> HttpResponse:
    """Listarlas lo puede quien ve la organización; crear una, quien tiene el permiso de claves.
    La clave se enseña solo en esta respuesta."""
    if request.method == "GET":
        organization = _organization(request, slug, Permission.READ)
        return _json({"keys": [_key(row) for row in list_keys(organization)]})
    organization = _organization(request, slug, Permission.KEYS)
    try:
        row, secret = create_key(organization, _text(_body(request), "name") or "")
    except AccessError as problem:
        raise Problem(400, "invalid_key", str(problem)) from None
    return _json({**_key(row), "key": secret.reveal()}, 201)


@endpoint("POST")
def revoke(request: HttpRequest, slug: str, identifier: str) -> HttpResponse:
    organization = _organization(request, slug, Permission.KEYS)
    try:
        row = revoke_key(organization, identifier)
    except AccessError as problem:
        raise Problem(404, "not_found", str(problem)) from None
    return _json(_key(row))


# --- Consumo


def _number(request: HttpRequest, name: str, default: int, top: int) -> int:
    text = request.GET.get(name)
    if text is None:
        return default
    if not text.isdecimal() or not 0 < int(text) <= top:
        raise Problem(400, "invalid_parameter", f"«{name}» va de 1 a {top}")
    return int(text)


@endpoint("GET")
def usage(request: HttpRequest, slug: str) -> HttpResponse:
    organization = _organization(request, slug, Permission.USAGE)
    days = _number(request, "days", 30, MAX_DAYS)
    try:
        by = By(request.GET.get("by", By.ALIAS))
    except ValueError:
        raise Problem(400, "invalid_parameter", f"«by» es {', '.join(By)}") from None
    try:
        found = totals(organization, days, by)
    except UsageError as problem:
        raise Problem(400, "invalid_parameter", str(problem)) from None
    rows = [
        {
            "name": row.name,
            "requests": row.requests,
            "failed": row.failed,
            "unknown": row.unknown,
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "average_ms": row.average_ms,
            "unpriced": row.unpriced,
            "costs": row.costs,
        }
        for row in found
    ]
    return _json({"days": days, "by": by.value, "usage": rows})


# --- Auditoría


def _moment(request: HttpRequest, name: str) -> datetime | None:
    text = request.GET.get(name)
    if text is None:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise Problem(400, "invalid_parameter", f"«{name}» es una fecha ISO 8601") from None
    # Sin zona, UTC: lo mismo en cualquier servidor.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _filtered(request: HttpRequest, rows: QuerySet[AuditEvent]) -> QuerySet[AuditEvent]:
    """``action``, ``actor`` y ``target`` exactos; ``since`` incluida y ``until`` excluida."""
    for name in ("action", "actor", "target"):
        if (value := request.GET.get(name)) is not None:
            rows = rows.filter(**{name: value})
    if (since := _moment(request, "since")) is not None:
        rows = rows.filter(created_at__gte=since)
    if (until := _moment(request, "until")) is not None:
        rows = rows.filter(created_at__lt=until)
    return rows.order_by("id")


def _event(row: AuditEvent) -> dict[str, object]:
    return {
        "id": str(row.id),
        "created_at": _when(row.created_at),
        "actor": row.actor,
        "action": row.action,
        "organization_id": None if row.organization_id is None else str(row.organization_id),
        "target": row.target,
        "details": row.details,
    }


def _cell(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    # Que una hoja de cálculo no lo tome por una fórmula.
    return "'" + text if text.startswith(FORMULA) else text


def _csv(rows: Iterable[AuditEvent]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    for row in rows:
        event = _event(row)
        writer.writerow([_cell("" if event[c] is None else event[c]) for c in COLUMNS])
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()
    yield buffer.getvalue()


def _jsonl(rows: Iterable[AuditEvent]) -> Iterator[str]:
    for row in rows:
        yield json.dumps(_event(row), ensure_ascii=False) + "\n"


def _audit(request: HttpRequest, rows: QuerySet[AuditEvent], name: str) -> HttpResponseBase:
    rows = _filtered(request, rows)
    shape = request.GET.get("format", "json")
    if shape in {"csv", "jsonl"}:
        # Exportar es todo lo que cumple los filtros, del más antiguo al más reciente.
        stream = _csv(rows.iterator()) if shape == "csv" else _jsonl(rows.iterator())
        response = StreamingHttpResponse(
            stream,
            content_type="text/csv; charset=utf-8" if shape == "csv" else "application/jsonl",
        )
        response["Content-Disposition"] = f'attachment; filename="{name}.{shape}"'
        response["Cache-Control"] = NO_STORE
        return response
    if shape != "json":
        raise Problem(400, "invalid_parameter", "«format» es json, jsonl o csv")
    if (after := request.GET.get("after")) is not None:
        try:
            rows = rows.filter(id__gt=UUID(after))
        except ValueError:
            raise Problem(400, "invalid_parameter", "«after» es el «id» de un hecho") from None
    limit = _number(request, "limit", PAGE, MAX_PAGE)
    page = list(rows[: limit + 1])
    more = len(page) > limit
    page = page[:limit]
    return _json(
        {"events": [_event(row) for row in page], "next": str(page[-1].id) if more else None}
    )


@endpoint("GET")
def organization_audit(request: HttpRequest, slug: str) -> HttpResponseBase:
    organization = _organization(request, slug, Permission.AUDIT)
    rows = AuditEvent.objects.filter(organization_id=organization.pk)
    return _audit(request, rows, f"kronllm-audit-{organization.slug}")


@endpoint("GET")
def instance_audit(request: HttpRequest) -> HttpResponseBase:
    """Toda la instancia, también lo que no es de ninguna organización. Solo el propietario."""
    if not allowed(_person(request), Permission.PLATFORM):
        raise Problem(403, "forbidden", "no tienes permiso para eso")
    rows = AuditEvent.objects.all()
    if (slug := request.GET.get("organization")) is not None:
        found = Organization.objects.filter(slug=slug).first()
        rows = rows.filter(organization_id=found.pk) if found else rows.none()
    return _audit(request, rows, "kronllm-audit")
