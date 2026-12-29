"""Qué impide que una aplicación reciba respuesta, y cómo arreglarlo.

Mira lo guardado, no ``kronllm.toml``. A cada proveedor le pide su lista de modelos, que no genera
nada. Va en orden: sin base de datos o sin clave maestra, lo demás no se puede saber.
"""

from collections.abc import Iterator

from django.conf import settings
from django.db import DatabaseError

from access.keys import list_keys
from access.models import ApiKey
from catalog.connection import Connection, Outcome, check_connection
from catalog.models import Alias, Destination, Provider
from catalog.services import CatalogError, published
from core import master_key
from core.master_key import MasterKeyError, MasterKeyMissing
from installation.report import Check, Status, broken_key
from installation.services import is_migrated, may_create_key
from providers.profiles import PROFILES, is_listed
from tenancy.models import Organization
from tenancy.services import default_organization

APPLY = "ejecuta «kronllm apply»"
FIXES = {
    Outcome.CREDENTIAL: f"pon una credencial válida en el archivo de credential_file y {APPLY}",
    Outcome.ADDRESS: f"corrige base_url en kronllm.toml y {APPLY}. Si está en tu red, autorízala "
    "en KRONLLM_PRIVATE_PROVIDERS. Si ese proveedor no lista modelos, pruébalo con una petición",
    Outcome.UNREACHABLE: "comprueba que el proveedor está en marcha y que se llega desde aquí: "
    "dentro de un contenedor, localhost es el propio contenedor",
    Outcome.UNAVAILABLE: "espera y repite; si sigue igual, mira el estado del proveedor",
}


def examine(organization: Organization | None = None) -> list[Check]:
    checks: list[Check] = []
    try:
        checks.extend(_examine(organization))
    except DatabaseError:
        # Sin el mensaje original: puede llevar el servidor y el usuario de la base.
        where = "KRONLLM_DATABASE_URL" if settings.KRONLLM.postgresql else "KRONLLM_DATA_DIR"
        fix = f"comprueba {where}, y que se puede leer y escribir ahí"
        checks = [Check("database", Status.ERROR, "unreachable", "no responde", fix)]
    return checks


def _examine(chosen: Organization | None) -> Iterator[Check]:
    if not is_migrated():
        detail, fix = "no está al día", "ejecuta «kronllm migrate»"
        yield Check("database", Status.ERROR, "not_migrated", detail, fix)
        return
    yield Check("database", Status.OK, "ok", "responde y está al día")
    key = _master_key()
    yield key
    if key.status == Status.OK:
        organization = chosen or default_organization()
        yield from _catalog(organization)
        yield _keys(organization)


def _master_key() -> Check:
    try:
        master_key.load(settings.KRONLLM)
    except MasterKeyMissing as error:
        fix = "recupérala de tu copia y ponla en ese archivo"
        if may_create_key():
            fix = "ejecuta «kronllm migrate»"
        return Check("master_key", Status.ERROR, "missing", str(error), fix)
    except MasterKeyError as error:
        return broken_key(str(error))
    return Check("master_key", Status.OK, "ok", "se puede leer")


def _catalog(organization: Organization) -> Iterator[Check]:
    answers: dict[str, Connection] = {}
    for provider in Provider.objects.in_organization(organization).order_by("name"):
        name = provider.name
        try:
            found = check_connection(organization, name)
        except CatalogError as error:
            fix = FIXES[Outcome.CREDENTIAL]
            yield Check("provider", Status.ERROR, "credential_unreadable", str(error), fix, name)
            continue
        answers[name] = found
        status = Status.OK if found.outcome == Outcome.OK else Status.ERROR
        yield Check("provider", status, found.outcome, found.detail, FIXES.get(found.outcome), name)
    aliases = list(Alias.objects.in_organization(organization).order_by("name"))
    for alias in aliases:
        yield _alias(alias, answers)
    if not aliases:
        fix = f"declara un proveedor y un alias en kronllm.toml y {APPLY}"
        yield Check("alias", Status.ERROR, "none", "todavía no hay ninguno", fix)


def _alias(alias: Alias, answers: dict[str, Connection]) -> Check:
    """Cada destino de la revisión en uso; el primero que falla da el resultado (T3-01)."""
    destinations = published(alias)
    for destination in destinations:
        if (
            problem := _destination(alias, destination, answers.get(destination.provider.name))
        ) is not None:
            return problem
    names = sorted({destination.provider.name for destination in destinations})
    if len(destinations) == 1:
        detail = f"lleva a un modelo que «{names[0]}» ofrece"
    else:
        detail = f"sus {len(destinations)} destinos están en la lista de su proveedor"
    return Check("alias", Status.OK, "ok", detail, name=alias.name)


def _destination(alias: Alias, destination: Destination, answer: Connection | None) -> Check | None:
    provider: Provider = destination.provider
    if answer is None or answer.outcome != Outcome.OK:
        detail = f"no se ha podido mirar: falla su proveedor, «{provider.name}»"
        fix = "arregla antes el proveedor"
        return Check("alias", Status.WARNING, "not_checked", detail, fix, alias.name)
    if not PROFILES[provider.kind].lists_what_is_asked:
        detail = f"«{provider.name}» no lista lo que se le pide: no se puede mirar"
        fix = "comprueba en el proveedor que existe; en Azure, el nombre del despliegue"
        return Check("alias", Status.WARNING, "not_checked", detail, fix, alias.name)
    if not is_listed(provider.kind, destination.model, answer.models):
        detail = f"«{provider.name}» no incluye ese modelo en su lista"
        fix = f"pon en model, en kronllm.toml, uno que tenga y {APPLY}"
        return Check("alias", Status.WARNING, "model_not_listed", detail, fix, alias.name)
    return None


def _keys(organization: Organization) -> Check:
    rows: list[ApiKey] = list(list_keys(organization))
    alive = sum(row.state == "activa" for row in rows)
    if alive:
        return Check("key", Status.OK, "ok", f"claves activas: {alive}")
    detail, fix = "ninguna aplicación puede entrar", "ejecuta «kronllm keys create app»"
    return Check("key", Status.ERROR, "none", detail, fix)
