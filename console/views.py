"""Las pantallas de la consola (T2-10): proveedores, alias, claves y consumo, en claro y oscuro.

Sin JavaScript: formularios que se envían. Cada cambio pasa por los mismos servicios que la
terminal, con quién lo hizo en la auditoría. Lo que no se puede deshacer se pide con POST y CSRF.
Nada secreto vuelve a la página: una credencial no se enseña nunca, y una clave de API solo en la
respuesta que la crea.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from access.keys import create_key, list_keys, revoke_key
from access.limits import TooManyAttempts
from access.members import allowed
from access.models import Membership, User
from access.permissions import Permission
from access.services import AccessError, InvalidCredentials, NewUser, log_in, log_out
from access.tokens import LIFETIMES, create_token, list_tokens, revoke_token
from audit.services import Actor, acting
from catalog.connection import check_connection
from catalog.models import Alias, Provider
from catalog.services import KINDS, CatalogError, published, save_alias, save_provider
from console import assets
from core.boundary import Boundary
from core.secret import Secret
from installation.health import failing
from installation.services import InstallationError, install_with_code, is_installed
from tenancy.models import Organization
from tenancy.services import default_organization
from usage.services import UsageError, totals

DAYS = 30
NO_STORE = "no-store"

type View = Callable[..., HttpResponse]


def _page(request: HttpRequest, template: str, status: int = 200, **context: Any) -> HttpResponse:
    response = render(request, f"console/{template}", context, status=status)
    response["Cache-Control"] = NO_STORE
    return response


def _organization(user: User) -> Organization | None:
    """El propietario ve la organización por defecto; los demás, la primera de la que son
    miembros. Elegir entre varias, por ahora, solo por la API de administración."""
    if user.is_owner:
        return default_organization()
    membership = (
        Membership.objects.across_organizations().filter(user=user).order_by("created_at").first()
    )
    return None if membership is None else membership.organization


def _with(permission: Permission) -> Callable[[View], View]:
    """Solo para quien tiene ``permission`` en su organización; lo demás, 403 sin más detalle."""

    def decorate(view: View) -> View:
        @wraps(view)
        def checked(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponse:
            user = request.user
            if not isinstance(user, User):  # LoginRequiredMiddleware ya lo exige
                return HttpResponseRedirect("/login/")
            organization = _organization(user)
            if organization is None or not allowed(user, permission, organization):
                return _page(request, "denied.html", 403)
            request.organization = organization  # type: ignore[attr-defined]
            with acting(Actor.CONSOLE, str(user.pk)):
                return view(request, *args, **kwargs)

        return checked

    return decorate


def _may(request: HttpRequest, permission: Permission) -> bool:
    user = request.user
    organization: Organization = request.organization  # type: ignore[attr-defined]
    return isinstance(user, User) and allowed(user, permission, organization)


def _context(request: HttpRequest, current: str) -> dict[str, Any]:
    return {
        "current": current,
        "may_providers": _may(request, Permission.PROVIDERS),
        "may_aliases": _may(request, Permission.ALIASES),
        "may_keys": _may(request, Permission.KEYS),
        "may_usage": _may(request, Permission.USAGE),
        "organization": request.organization,  # type: ignore[attr-defined]
    }


# --- Entrar


@login_not_required
@require_http_methods(["GET", "POST"])
def login(request: HttpRequest) -> HttpResponse:
    if not is_installed():
        return HttpResponseRedirect("/setup/")
    if request.method == "GET":
        return _page(request, "login.html")
    email = request.POST.get("email", "")
    try:
        log_in(request, email, request.POST.get("password", ""))
    except InvalidCredentials:
        error = "El correo o la contraseña no son correctos."
        return _page(request, "login.html", 401, error=error, email=email)
    except TooManyAttempts as limit:
        response = _page(request, "login.html", 429, error=str(limit).capitalize() + ".")
        response["Retry-After"] = str(limit.retry_after)
        return response
    return HttpResponseRedirect("/")


@login_not_required
@require_http_methods(["GET", "POST"])
def setup(request: HttpRequest) -> HttpResponse:
    """Crea al propietario con el código de «kronllm setup-code»: solo lo tiene quien controla el
    servidor. Una vez instalado, esta página ya no existe."""
    if is_installed():
        raise Http404
    if request.method == "GET":
        return _page(request, "setup.html")
    email, name = request.POST.get("email", ""), request.POST.get("name", "")
    owner = NewUser(email, request.POST.get("password", ""), name=name)
    again = {"email": email, "name": name}
    try:
        install_with_code(request.POST.get("code", ""), owner)
    except ValidationError as invalid:
        return _page(request, "setup.html", 400, errors=invalid.messages, **again)
    except TooManyAttempts as limit:
        response = _page(request, "setup.html", 429, errors=[str(limit)], **again)
        response["Retry-After"] = str(limit.retry_after)
        return response
    except InstallationError:
        errors = ["El código no vale: pide otro con «kronllm setup-code»."]
        return _page(request, "setup.html", 400, errors=errors, **again)
    log_in(request, owner.email, owner.password)
    return HttpResponseRedirect("/")


@require_POST
def logout(request: HttpRequest) -> HttpResponse:
    log_out(request)
    return HttpResponseRedirect("/login/")


# --- Pantallas


@require_GET
@_with(Permission.READ)
def home(request: HttpRequest) -> HttpResponse:
    organization = request.organization  # type: ignore[attr-defined]
    counts = {
        "providers": Provider.objects.in_organization(organization).count(),
        "aliases": Alias.objects.in_organization(organization).count(),
        "keys": list_keys(organization).filter(revoked_at=None).count(),
    }
    base = (settings.KRONLLM.public_url or f"{request.scheme}://{request.get_host()}") + "/v1"
    return _page(request, "home.html", counts=counts, base_url=base, **_context(request, "home"))


@require_http_methods(["GET", "POST"])
@_with(Permission.READ)
def providers(request: HttpRequest) -> HttpResponse:
    organization = request.organization  # type: ignore[attr-defined]
    context = _context(request, "providers")
    status, error, saved, checked = 200, None, None, None
    if request.method == "POST":
        if not context["may_providers"]:
            return _page(request, "denied.html", 403)
        if "check" in request.POST:
            checked = (request.POST["check"], _check(organization, request.POST["check"]))
        else:
            saved, error = _save_provider(organization, request.POST)
            status = 400 if error else 200
    rows = Provider.objects.in_organization(organization).order_by("name")
    return _page(
        request,
        "providers.html",
        status,
        rows=rows,
        kinds=KINDS,
        boundaries=[boundary.value for boundary in Boundary],
        error=error,
        saved=saved,
        checked=checked,
        form=request.POST if error else {},
        **context,
    )


def _save_provider(organization: Organization, form: Any) -> tuple[str | None, str | None]:
    name = form.get("name", "").strip()
    credential = form.get("credential", "")
    try:
        save_provider(
            organization,
            name,
            form.get("kind", ""),
            base_url=form.get("base_url", "").strip() or None,
            credential=Secret(credential) if credential else None,
            boundary=form.get("boundary", Boundary.EXTERNAL),
        )
    except CatalogError as error:
        return None, str(error)
    return name, None


def _check(organization: Organization, name: str) -> str:
    try:
        found = check_connection(organization, name)
    except CatalogError as error:
        return str(error)
    return f"{found.outcome.value}: {found.detail}"


@require_http_methods(["GET", "POST"])
@_with(Permission.READ)
def aliases(request: HttpRequest) -> HttpResponse:
    organization = request.organization  # type: ignore[attr-defined]
    context = _context(request, "aliases")
    status, error, saved = 200, None, None
    if request.method == "POST":
        if not context["may_aliases"]:
            return _page(request, "denied.html", 403)
        name = request.POST.get("name", "").strip()
        try:
            save_alias(
                organization,
                name,
                provider=request.POST.get("provider", ""),
                model=request.POST.get("model", "").strip(),
            )
            saved = name
        except CatalogError as problem:
            status, error = 400, str(problem)
    rows = [
        (alias, published(alias))
        for alias in Alias.objects.in_organization(organization).order_by("name")
    ]
    names = Provider.objects.in_organization(organization).order_by("name")
    return _page(
        request,
        "aliases.html",
        status,
        rows=rows,
        providers=names.values_list("name", flat=True),
        error=error,
        saved=saved,
        form=request.POST if error else {},
        **context,
    )


@require_http_methods(["GET", "POST"])
@_with(Permission.READ)
def keys(request: HttpRequest) -> HttpResponse:
    organization = request.organization  # type: ignore[attr-defined]
    context = _context(request, "keys")
    status, error, created, revoked = 200, None, None, None
    if request.method == "POST":
        if not context["may_keys"]:
            return _page(request, "denied.html", 403)
        try:
            if "revoke" in request.POST:
                revoked = revoke_key(organization, request.POST["revoke"]).name
            else:
                row, secret = create_key(organization, request.POST.get("name", "").strip())
                created = (row.name, secret.reveal())
        except AccessError as problem:
            status, error = 400, str(problem)
    rows = list_keys(organization).order_by("-created_at")
    return _page(
        request,
        "keys.html",
        status,
        rows=rows,
        error=error,
        created=created,
        revoked=revoked,
        **context,
    )


@require_http_methods(["GET", "POST"])
@_with(Permission.READ)
def tokens(request: HttpRequest) -> HttpResponse:
    """Los tokens de la API de administración de quien entra (T4-08). Solo los suyos: valen lo que
    valga su cuenta, así que no hace falta otro permiso."""
    user: User = request.user  # type: ignore[assignment]
    status, error, created, revoked = 200, None, None, None
    if request.method == "POST":
        try:
            if "revoke" in request.POST:
                revoked = revoke_token(user, request.POST["revoke"]).name
            else:
                days = request.POST.get("days", "")
                row, secret = create_token(
                    user,
                    request.POST.get("name", "").strip(),
                    int(days) if days.isdecimal() else 0,
                )
                created = (row.name, secret.reveal())
        except AccessError as problem:
            status, error = 400, str(problem)
    return _page(
        request,
        "tokens.html",
        status,
        rows=list_tokens(user),
        lifetimes=LIFETIMES,
        error=error,
        created=created,
        revoked=revoked,
        **_context(request, "tokens"),
    )


@require_GET
@_with(Permission.USAGE)
def usage(request: HttpRequest) -> HttpResponse:
    organization = request.organization  # type: ignore[attr-defined]
    problem: str | None = None
    try:
        found = totals(organization, DAYS)
    except UsageError as error:
        found, problem = [], str(error)
    return _page(
        request, "usage.html", rows=found, days=DAYS, error=problem, **_context(request, "usage")
    )


# --- Sondas, para el papel ``console``


@login_not_required
@require_GET
def live(request: HttpRequest) -> HttpResponse:
    return JsonResponse({"ok": True}, headers={"Cache-Control": NO_STORE})


@login_not_required
@require_GET
def ready(request: HttpRequest) -> HttpResponse:
    broken = list(failing())
    body = {"ok": not broken, "failing": broken}
    return JsonResponse(body, status=503 if broken else 200, headers={"Cache-Control": NO_STORE})


# --- KronDesignSystem


@login_not_required
@require_GET
def kds(request: HttpRequest, path: str) -> HttpResponse:
    if (data := assets.read(path)) is None:
        raise Http404
    response = HttpResponse(data, content_type=assets.ASSETS[path].content_type)
    # La versión va en la dirección: otra versión es otra dirección.
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
