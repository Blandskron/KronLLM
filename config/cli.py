"""La orden ``kronllm``: preparar la instancia, administrarla y atender peticiones."""

import argparse
import getpass
import os
import sys
from collections.abc import Sequence
from contextlib import suppress
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from access.models import ApiKey
    from core.secret import Secret
    from core.settings import ConfigurationError
    from gateway.replica import Sole
    from installation.report import Check
    from routing.shared import Coordinator
    from tenancy.models import Organization
    from usage.models import RequestRecord


class Mistake(Exception):
    """Algo que debe corregir quien escribe la orden."""


# El código que acompaña a cada fallo, por su clase y en este orden: una subclase antes que su
# clase. Son estables y el manual los explica (docs/integrar.md#errores-de-las-órdenes).
CODES = (
    ("core.master_key.MasterKeyError", "master_key"),
    ("core.settings.ConfigurationError", "configuration"),
    ("config.cli.Mistake", "order"),
    ("access.services.AccessError", "access"),
    ("catalog.services.CatalogError", "catalog"),
    ("installation.services.InstallationError", "installation"),
    ("usage.services.UsageError", "usage"),
    ("tenancy.services.TenancyError", "tenancy"),
    ("usage.budgets.BudgetError", "budget"),
    ("django.core.exceptions.ValidationError", "invalid"),
    ("django.db.utils.Error", "database"),
)
# Los que no salen de una excepción.
NOT_READY = "not_ready"


def _code(error: Exception) -> str:
    """Por nombre: importar aquí las clases arrancaría Django antes de tiempo."""
    names = {f"{kind.__module__}.{kind.__qualname__}" for kind in type(error).__mro__}
    return next(code for name, code in CODES if name in names)


def _password(file: Path | None) -> str:
    """Nunca como argumento: quedaría en el historial y en la lista de procesos."""
    if file is not None:
        try:
            return file.read_text(encoding="utf-8").rstrip("\r\n")
        except OSError, UnicodeDecodeError:
            raise Mistake("no se puede leer el archivo de --password-file") from None
    if not sys.stdin.isatty():
        raise Mistake("no hay terminal: usa --password-file, o «docker run -it»")
    password = getpass.getpass("Contraseña: ")
    if password != getpass.getpass("Repítela: "):
        raise Mistake("las contraseñas no coinciden")
    return password


def _migrate() -> None:
    from django.core.management import call_command

    from installation import services

    call_command("migrate", interactive=False, verbosity=0)
    services.prepare()
    print("Base de datos al día.")
    if not services.is_installed():
        print("Falta el propietario: «kronllm create-owner» o «kronllm setup-code».")


def _setup_code() -> None:
    from installation.services import CODE_LIFETIME, issue_code

    code, _ = issue_code()
    # Solo el código va a la salida estándar. No se puede volver a enseñar.
    print(code)
    minutes = int(CODE_LIFETIME.total_seconds() // 60)
    print(f"Sirve una vez, caduca en {minutes} minutos y anula el anterior.", file=sys.stderr)


def _create_owner(email: str, name: str, password_file: Path | None) -> None:
    from access.services import NewUser
    from installation import services

    if services.is_installed():
        raise services.AlreadyInstalled
    user = services.install_from_terminal(NewUser(email, _password(password_file), name))
    print(f"Propietario creado: {user.email}")


def _recover_owner(email: str | None, password_file: Path | None) -> None:
    from access.services import owner_emails, recover_owner

    if email is None:
        match owner_emails():
            case []:
                raise Mistake("todavía no hay propietario: usa «kronllm create-owner»")
            case [only]:
                email = only
            case several:
                raise Mistake(f"hay varios propietarios; elige con --email: {', '.join(several)}")
    print(f"Contraseña nueva para {email}.", file=sys.stderr)
    user = recover_owner(email, _password(password_file))
    print(f"Contraseña cambiada y sesiones cerradas: {user.email}")


def _rotate_master_key() -> None:
    from installation.services import rotate_master_key

    if rotate_master_key():
        print("Clave maestra cambiada, con las credenciales cifradas de nuevo.")
        print("Haz otra copia: las anteriores solo se abren con la clave de entonces.")
    else:
        print("Las credenciales usan la primera clave del archivo. Ya puedes quitar las demás.")


def _backup(destination: Path) -> None:
    from installation.backup import backup

    keyring = backup(destination)
    print(f"Copia hecha en {destination}.")
    print(
        f"Se abre con la clave maestra {keyring.current.id}. Guárdala aparte, no junto a la copia: "
        "sin ella no se recupera, y con las dos se abren las credenciales.",
        file=sys.stderr,
    )


def _restore(source: Path, key: Path | None) -> None:
    from installation.backup import restore

    restore(source, key)
    print("Copia restaurada y al día. Comprueba el resto con «kronllm doctor».")


def _apply(file: Path) -> None:
    from catalog.declared import Change, apply, read

    for done in apply(_organization(), read(file)):
        # Lo que el archivo no nombra no es el resultado de la orden: va aparte.
        where = sys.stderr if done.change == Change.UNDECLARED else sys.stdout
        print(f"{done.kind} {done.name}: {done.change}", file=where)


def _doctor(*, as_json: bool) -> int:
    from installation.doctor import examine

    return _tell(examine(None if _chosen is None else _organization()), as_json=as_json)


def _tell(checks: Sequence[Check], *, as_json: bool) -> int:
    from installation import report

    print(report.as_json(checks) if as_json else report.as_text(checks))
    return 0 if report.passed(checks) else 1


def _not_configured(error: ConfigurationError) -> Check:
    """Django no arranca: ``doctor`` debe decirlo igual."""
    from core.master_key import MasterKeyError
    from installation.report import Check, Status, broken_key

    if isinstance(error, MasterKeyError):
        return broken_key(str(error))
    fix = "corrige esa variable de entorno; están en docs/arquitectura.md"
    return Check("configuration", Status.ERROR, "invalid", str(error), fix)


def _create_key(
    name: str,
    aliases: list[str] | None,
    days: int | None,
    *,
    local: bool,
    per_minute: int | None,
    at_once: int | None,
    project: str | None = None,
) -> None:
    from access.keys import create_key
    from catalog.services import check_aliases
    from tenancy.services import project as find_project

    organization = _organization()
    if aliases is not None:
        check_aliases(organization, aliases)
    try:
        lifetime = None if days is None else timedelta(days=days)
    except OverflowError:
        raise Mistake("--days es demasiado grande") from None
    row, key = create_key(
        organization,
        name,
        aliases=aliases,
        lifetime=lifetime,
        local_only=local,
        per_minute=per_minute,
        at_once=at_once,
        project=find_project(organization, project),
    )
    # Solo la clave va a la salida estándar, para guardarla sin enseñarla.
    print(key.reveal())
    print(f"{_describe(row)}. No se puede volver a enseñar.", file=sys.stderr)


def _describe(row: ApiKey) -> str:
    aliases = "todos los alias" if row.aliases is None else ", ".join(row.aliases)
    if not row.project.is_default:
        aliases += f", proyecto {row.project.slug}"
    if row.local_only:
        aliases += ", solo locales"
    if row.per_minute is not None:
        aliases += f", {row.per_minute} por minuto"
    if row.at_once is not None:
        aliases += f", {row.at_once} a la vez"
    until = "no caduca" if row.expires_at is None else f"caduca el {row.expires_at:%Y-%m-%d}"
    return f"{row}  {row.name}  {row.state}  {aliases}  {until}"


def _list_keys() -> None:
    from access.keys import list_keys

    rows = list(list_keys(_organization()))
    for row in rows:
        print(_describe(row))
    if not rows:
        print("Todavía no hay claves: «kronllm keys create».", file=sys.stderr)


def _revoke_key(identifier: str) -> None:
    from access.keys import revoke_key

    row = revoke_key(_organization(), identifier)
    print(f"Clave revocada: {row} ({row.name}).")


def _orgs(action: str, slug: str, name: str) -> None:
    from tenancy.services import create_organization, organizations

    if action == "create":
        found = create_organization(slug, name)
        print(f"Organización creada: {found.slug}. Sus órdenes llevan --org {found.slug}.")
        return
    for found in organizations():
        mark = "  (de la instalación)" if found.is_default else ""
        print(f"{found.slug}  {found.name}{mark}")


def _projects(action: str, slug: str, name: str) -> None:
    from tenancy.services import create_project, projects

    organization = _organization()
    if action == "create":
        found = create_project(organization, slug, name)
        print(f"Proyecto creado: {found.slug}. Sus claves, con --project {found.slug}.")
        return
    for found in projects(organization):
        mark = "  (principal)" if found.is_default else ""
        print(f"{found.slug}  {found.name}{mark}")


_chosen: str | None = None


def _organization() -> Organization:
    """La de ``--org``, o la de la instalación."""
    from tenancy.services import organization

    return organization(_chosen)


def _policy(
    action: str,
    project: str | None,
    models: list[str] | None,
    *,
    local: bool,
    max_output: int | None,
) -> None:
    from access.policy import clear_policy, rules, set_policy
    from tenancy.services import project as find_project

    organization = _organization()
    chosen = None if project is None else find_project(organization, project)
    if action == "set":
        set_policy(
            organization,
            project=chosen,
            allowed=models,
            local_only=local,
            max_output_tokens=max_output,
        )
    elif action == "clear":
        clear_policy(organization, chosen)
    found = rules(organization, chosen)
    allowed = "todos" if found.allowed is None else ", ".join(sorted(found.allowed))
    print(f"modelos: {allowed}")
    print(f"solo local: {'sí' if found.local_only else 'no'}")
    print(f"salida máxima: {found.max_output_tokens or 'sin tope'}")


def _webhook(action: str, url: str) -> None:
    from catalog.webhooks import remove_webhook, set_webhook, webhook

    organization = _organization()
    if action == "set":
        secret = set_webhook(organization, url)
        # Solo el secreto va a la salida estándar, para guardarlo sin enseñarlo.
        print(secret.reveal())
        text = "Firma cada aviso en x-kronllm-signature. No se puede volver a enseñar."
        print(text, file=sys.stderr)
    elif action == "remove":
        remove_webhook(organization)
        print("Webhook quitado.")
    elif (found := webhook(organization)) is not None:
        print(found.url)
    else:
        print("Sin webhook: «kronllm webhook set https://…».", file=sys.stderr)


def _budgets(
    action: str,
    amount: str,
    currency: str,
    project: str | None,
    key: str | None,
    alerts: list[int] | None = None,
) -> None:
    from access.keys import find_key
    from catalog.prices import shown
    from tenancy.services import project as find_project
    from usage.budgets import DEFAULT_ALERTS, budgets, describe, remove_budget, set_budget

    organization = _organization()
    chosen = None if project is None else find_project(organization, project)
    owner = None if key is None else find_key(organization, key)
    if action == "set":
        row = set_budget(
            organization,
            amount,
            currency,
            project=chosen,
            key=owner,
            alerts=DEFAULT_ALERTS if alerts is None else alerts,
        )
        print(f"Presupuesto de {describe(row)}: {shown(row.limit)} {row.currency} al mes.")
        return
    if action == "remove":
        remove_budget(organization, currency, project=chosen, key=owner)
        print("Presupuesto quitado.")
        return
    rows = budgets(organization)
    for row in rows:
        amounts = f"gastado {shown(row.spent)}, reservado {shown(row.reserved)}"
        amounts += ", avisos " + (" ".join(f"{value}%" for value in row.alerts) or "ninguno")
        print(f"{describe(row)}  {shown(row.limit)} {row.currency} al mes  {amounts}")
    if not rows:
        print("Sin presupuestos: «kronllm budgets set 50 USD».", file=sys.stderr)


def _prices() -> None:
    from catalog.prices import prices, shown

    rows = prices(_organization())
    for row in rows:
        amounts = " ".join(
            f"{name}={shown(getattr(row, name))}"
            for name in ("input", "output", "cache_read", "cache_write")
        )
        print(f"{row.provider} {row.model}  desde {row.since:%Y-%m-%d}  {row.currency}  {amounts}")
        print(f"    {row.source}")
    if not rows:
        print("Sin precios: el costo es desconocido. Se declaran en [[prices]].", file=sys.stderr)


def _members(action: str, email: str, role: str) -> None:
    from access.members import TERMINAL, grant, members, revoke

    organization = _organization()
    match action:
        case "list":
            rows = members(TERMINAL, organization)
            for found, given in rows:
                print(f"{found}  {given}")
            if not rows:
                print("Nadie tiene rol todavía: «kronllm members grant».", file=sys.stderr)
        case "grant":
            grant(TERMINAL, organization, email, role)
            print(f"{email} es {role} en {organization.slug}.")
        case "revoke":
            revoke(TERMINAL, organization, email)
            print(f"{email} ya no tiene rol en {organization.slug}.")


def _revisions(name: str) -> None:
    from catalog.services import revisions

    for number, current, lines in revisions(_organization(), name):
        print(f"{number}{' (en uso)' if current else ''}")
        for line in lines:
            print(f"  {line}")


def _use_revision(name: str, number: int) -> None:
    from catalog.services import use_revision

    use_revision(_organization(), name, number)
    # Se dice: el próximo «apply» publicará lo que diga el archivo, si es distinto.
    print(f"{name} usa la revisión {number}. «kronllm apply» publicará la del archivo si difiere.")


def _audit() -> None:
    import json

    from audit.services import events

    for event in events():
        entry = {
            "time": event.created_at.isoformat(),
            "actor": event.actor,
            "action": event.action,
            "target": event.target,
            "organization": event.organization_id and str(event.organization_id),
            "details": event.details,
        }
        # En ASCII: al redirigirlo, Windows no escribe UTF-8.
        print(json.dumps(entry))


def _usage(days: int, by: str, *, each: bool, as_json: bool) -> None:
    import json
    from dataclasses import asdict

    from usage.services import By, requests, totals

    organization = _organization()
    if each:
        for row in requests(organization, days):
            print(json.dumps(_request(row)))
        return
    found = totals(organization, days, By(by))
    if as_json:
        print(json.dumps({"days": days, "by": by, "totals": [asdict(t) for t in found]}, indent=2))
        return
    if not found:
        print("No hay peticiones en esos días.", file=sys.stderr)
        return
    width = max(len(by), *(len(total.name) for total in found))
    titles = ("peticiones", "fallidas", "entrada", "salida", "sin dato", "media ms", "sin precio")
    print(f"{by:<{width}}" + "".join(f"{title:>13}" for title in titles) + f"{'costo':>13}")
    for total in found:
        tokens = (total.input_tokens, total.output_tokens, total.unknown)
        numbers = (total.requests, total.failed, *tokens, total.average_ms, total.unpriced)
        spent = ", ".join(f"{amount} {currency}" for currency, amount in total.costs.items())
        line = f"{total.name:<{width}}" + "".join(f"{number:>13}" for number in numbers)
        print(f"{line}{spent or '-':>13}")


def _request(row: RequestRecord) -> dict[str, object]:
    from catalog.prices import shown

    names = ("kind", "alias", "provider", "model", "stream", "attempts", "status", "code")
    tokens = ("input", "cache_read", "cache_write", "output", "reasoning")
    return {
        "time": row.started_at.isoformat(),
        "request_id": str(row),
        "key": str(row.api_key),
        **{name: getattr(row, name) for name in names},
        "duration_ms": row.duration_ms,
        "first_ms": row.first_ms,
        **{f"{name}_tokens": getattr(row, f"{name}_tokens") for name in tokens},
        "cost": None if row.cost is None else shown(row.cost),
        "currency": row.price.currency if row.price is not None else None,
        "cost_source": row.cost_source,
    }


def _serve(host: str, port: int, *, migrate: bool, role: str = "all") -> None:
    import uvicorn
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connections

    from config.server import compose, listen
    from core import logs, master_key
    from core.settings import read_metrics_token
    from gateway.app import create_app
    from gateway.tracing import Tracing
    from installation.health import failing
    from installation.services import is_migrated, prepare

    if migrate:
        # Como «kronllm migrate», sin escribir en la salida estándar: es la del registro.
        call_command("migrate", interactive=False, verbosity=0)
        prepare()
    # Todo lo que falle, mejor antes de abrir el puerto que en la primera petición.
    if not is_migrated():
        raise Mistake("la base de datos no está al día: ejecuta «kronllm migrate»")
    master_key.load(settings.KRONLLM)
    connections.close_all()
    logs.configure()
    if role == "worker":
        import asyncio

        from gateway.worker import work

        print("KronLLM trabaja como worker. Se detiene con Ctrl+C.", file=sys.stderr)
        with suppress(KeyboardInterrupt):
            asyncio.run(work(settings.KRONLLM.private_providers))
        return
    chosen = settings.KRONLLM
    data, sole = None, None
    if role in {"all", "gateway"}:
        token = None
        if chosen.metrics_token_file is not None:
            token = read_metrics_token(chosen.metrics_token_file)
        traces = Tracing(chosen.otlp_endpoint)
        shared, sole = _shared(chosen.valkey_url, port)
        data = create_app(
            failing,
            chosen.private_providers,
            worker=role == "all",
            metrics_token=token,
            traces=traces,
            shared=shared,
        )
    console = None
    if role in {"all", "console"}:
        from django.core.asgi import get_asgi_application

        console = get_asgi_application()
    server = uvicorn.Server(listen(compose(data, console), host, port))
    where = f"[{host}]" if ":" in host else host
    said = {
        "all": f"las aplicaciones en http://{where}:{port}/v1 y la consola en /",
        "gateway": f"las aplicaciones en http://{where}:{port}/v1",
        "console": f"la consola en http://{where}:{port}/",
    }[role]
    print(f"KronLLM atiende {said}. Se detiene con Ctrl+C.", file=sys.stderr)
    try:
        with suppress(KeyboardInterrupt):
            server.run()
    finally:
        if sole is not None:
            sole.close()
    if not server.started:
        raise Mistake("el servidor no pudo arrancar")


def _shared(url: Secret[str] | None, port: int) -> tuple[Coordinator | None, Sole | None]:
    """Con Valkey, ritmo y cortes compartidos; sin él, esta debe ser la única réplica (T5-02)."""
    import asyncio

    from core.valkey import Valkey, ValkeyError
    from gateway.app import Limits
    from gateway.replica import ALONE, Sole
    from routing.shared import Distributed

    if url is None:
        sole = Sole(port)
        if not sole.take():
            raise Mistake(ALONE)
        return None, sole

    async def check() -> None:
        valkey = Valkey(url)
        try:
            await valkey.ping()
        finally:
            await valkey.aclose()

    try:
        asyncio.run(check())
    except ValkeyError as error:
        raise Mistake(f"no se puede hablar con Valkey en KRONLLM_VALKEY_URL ({error})") from None
    # No se conecta hasta usarse, ya dentro del bucle del servidor.
    return Distributed(Valkey(url), lease=Limits().total + 60), None


def _health(port: int) -> int:
    from core.net import probe

    if (status := probe(port)) == 200:
        print("KronLLM está listo.")
        return 0
    state = "no responde" if status is None else f"no está listo (HTTP {status})"
    return _fail(f"{state} en el puerto {port}; «kronllm doctor» dice por qué", NOT_READY)


def _port(text: str) -> int:
    if not text.isdecimal() or not 0 < int(text) < 65536:
        raise argparse.ArgumentTypeError("un puerto va de 1 a 65535")
    return int(text)


def _parser() -> argparse.ArgumentParser:
    # Con abreviaturas, «--password X» valdría por «--password-file X».
    parser = argparse.ArgumentParser(
        prog="kronllm", description="KronLLM by BLANDSKRON", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"kronllm {version('kronllm')}")
    text = "la organización, por su identificador; sin decirlo, la de la instalación"
    parser.add_argument("--org", metavar="ORGANIZACIÓN", help=text)
    orders = parser.add_subparsers(dest="order", metavar="orden")

    def order(name: str, text: str) -> argparse.ArgumentParser:
        return orders.add_parser(name, help=text, description=text, allow_abbrev=False)

    def password(command: argparse.ArgumentParser) -> None:
        text = "archivo con la contraseña; sin él, se pide sin mostrarla"
        command.add_argument("--password-file", type=Path, metavar="ARCHIVO", help=text)

    order("migrate", "Prepara o actualiza la base de datos y, la primera vez, la clave maestra.")
    order("setup-code", "Da el código para crear al propietario desde el navegador.")
    create = order("create-owner", "Crea al propietario sin navegador. Solo la primera vez.")
    create.add_argument("--email", required=True)
    create.add_argument("--name", default="")
    password(create)
    recover = order("recover-owner", "Pone otra contraseña al propietario y cierra sus sesiones.")
    recover.add_argument("--email", help="hace falta si hay varios")
    password(recover)
    order("rotate-master-key", "Cambia la clave maestra y vuelve a cifrar las credenciales.")
    text = "Copia la base en un archivo, también con «serve» en marcha. Sin la clave maestra."
    copy = order("backup", text)
    copy.add_argument("destination", type=Path, metavar="ARCHIVO")
    text = "Restaura una copia en una carpeta de datos sin base. Comprueba que la clave la abre."
    restore = order("restore", text)
    restore.add_argument("source", type=Path, metavar="ARCHIVO", help="la copia")
    text = "la clave maestra de cuando se hizo la copia, si no está ya en su sitio"
    restore.add_argument("--key", type=Path, metavar="ARCHIVO", help=text)
    text = "Crea o cambia los proveedores y alias que dice kronllm.toml. No borra nada."
    apply = order("apply", text)
    text = "kronllm.toml de esta carpeta, si no se dice"
    apply.add_argument("--file", type=Path, default="kronllm.toml", metavar="ARCHIVO", help=text)
    text = "Dice qué falla y cómo arreglarlo. Pide a cada proveedor su lista de modelos; no gasta."
    doctor = order("doctor", text)
    doctor.add_argument("--json", action="store_true", help="para que lo lea un programa")
    text = "Escribe el manual para integrar KronLLM en un proyecto. No necesita configuración."
    guide = order("guide", text)
    text = "en vez del manual, el compose.yaml con la imagen de esta versión"
    guide.add_argument("--compose", action="store_true", help=text)
    order("audit", "Escribe los cambios administrativos, uno por línea en JSON.")
    text = "Peticiones, tokens y tiempo, por alias. No enseña contenido: no se guarda."
    usage = order("usage", text)
    usage.add_argument("--days", type=int, default=30, metavar="DÍAS", help="30 si no se dice")
    text = "suma por alias, por clave, por proveedor y modelo o por proyecto"
    choices = ("alias", "key", "provider", "project")
    usage.add_argument("--by", choices=choices, default="alias", help=text)
    shape = usage.add_mutually_exclusive_group()
    shape.add_argument("--json", action="store_true", help="los totales, para un programa")
    text = "en vez de sumar, cada petición, una por línea en JSON"
    shape.add_argument("--each", action="store_true", help=text)
    serve = order(
        "serve", "Atiende a las aplicaciones en /v1, como la API de OpenAI, y la consola."
    )
    # Solo este equipo, salvo que se pida: sin TLS, la clave viaja a la vista.
    serve.add_argument("--host", default="127.0.0.1", help="0.0.0.0 dentro de un contenedor")
    serve.add_argument("--port", type=_port, default=8070, help="8070 si no se dice")
    text = "antes, prepara o actualiza la base, como «kronllm migrate»"
    serve.add_argument("--migrate", action="store_true", help=text)
    text = "all, todo en uno; gateway, solo /v1; console, solo la consola; worker, solo los avisos"
    roles = ("all", "gateway", "console", "worker")
    serve.add_argument("--role", choices=roles, default="all", help=text)
    health = order("health", "Dice si «serve», en este mismo equipo, está listo. Para la sonda.")
    health.add_argument("--port", type=_port, default=8070, help="8070 si no se dice")
    keys = order("keys", "Claves de API: con ellas entran las aplicaciones.")
    actions = keys.add_subparsers(dest="action", metavar="acción", required=True)

    def action(name: str, text: str) -> argparse.ArgumentParser:
        return actions.add_parser(name, help=text, description=text, allow_abbrev=False)

    new = action("create", "Crea una clave y escribe solo la clave. No se puede volver a enseñar.")
    new.add_argument("name", metavar="aplicación")
    new.add_argument("--project", metavar="PROYECTO", help="el proyecto; sin decirlo, el principal")
    new.add_argument("--alias", action="append", help="limita la clave a este alias; se repite")
    new.add_argument("--days", type=int, metavar="DÍAS", help="caduca pasados estos días")
    text = 'solo proveedores con boundary = "local": nada sale de tu red por ningún alias'
    new.add_argument("--local", action="store_true", help=text)
    text = "peticiones por minuto, como mucho; se pueden gastar de golpe las ahorradas"
    new.add_argument("--per-minute", type=int, metavar="N", help=text)
    new.add_argument("--at-once", type=int, metavar="N", help="peticiones en curso a la vez")
    action("list", "Enseña las claves, sin su secreto.")
    revoke = action("revoke", "Anula una clave en 5 segundos o menos.")
    revoke.add_argument("identifier", metavar="identificador", help="como kllm_…, de «keys list»")
    aliases = order("alias", "Revisiones de un alias: cada «apply» que lo cambia publica una.")
    steps = aliases.add_subparsers(dest="action", metavar="acción", required=True)

    def step(name: str, text: str) -> argparse.ArgumentParser:
        return steps.add_parser(name, help=text, description=text, allow_abbrev=False)

    listed = step("revisions", "Enseña sus revisiones y sus destinos, la más nueva primero.")
    listed.add_argument("name", metavar="alias")
    use = step("use", "Vuelve a una revisión anterior, o a otra: las aplicaciones no se enteran.")
    use.add_argument("name", metavar="alias")
    use.add_argument("revision", type=int, metavar="revisión")
    groups = order("orgs", "Organizaciones de la instancia: cada una ve solo lo suyo.")
    kinds = groups.add_subparsers(dest="action", metavar="acción", required=True)
    made = kinds.add_parser("create", help="Crea una organización con su proyecto principal.")
    made.add_argument("slug", metavar="identificador", help="en minúsculas, como «ventas»")
    made.add_argument("--name", default="", help="el nombre que se enseña")
    kinds.add_parser("list", help="Enseña las organizaciones.")
    works = order("projects", "Proyectos de la organización: cada clave es de uno.")
    sorts = works.add_subparsers(dest="action", metavar="acción", required=True)
    started = sorts.add_parser("create", help="Crea un proyecto en la organización.")
    started.add_argument("slug", metavar="identificador", help="en minúsculas, como «web»")
    started.add_argument("--name", default="", help="el nombre que se enseña")
    sorts.add_parser("list", help="Enseña los proyectos de la organización.")
    money = order("budgets", "Presupuestos mensuales: al acabarse, 429 budget_exceeded.")
    plans = money.add_subparsers(dest="action", metavar="acción", required=True)

    def plan(name: str, text: str) -> argparse.ArgumentParser:
        found = plans.add_parser(name, help=text, description=text, allow_abbrev=False)
        if name != "list":
            where = found.add_mutually_exclusive_group()
            where.add_argument("--project", metavar="PROYECTO", help="de ese proyecto")
            where.add_argument("--key", metavar="kllm_…", help="de esa clave")
        return found

    fixed = plan(
        "set",
        "Límite de gasto al mes; sin --project ni --key, de toda la organización.",
    )
    fixed.add_argument("amount", metavar="importe", help="como 50 o 12.5")
    fixed.add_argument("currency", metavar="moneda", help="la de los precios, como USD")
    text = "avisa por el webhook al llegar a este porcentaje; se repite. Sin él, 80 y 100"
    fixed.add_argument("--alert", type=int, action="append", metavar="PORCENTAJE", help=text)
    plan("list", "Cada presupuesto con lo gastado y lo reservado este mes.")
    dropped = plan("remove", "Quita un presupuesto.")
    dropped.add_argument("currency", metavar="moneda")
    rules = order("policy", "Mínimos de la organización, que un proyecto solo puede endurecer.")
    acts = rules.add_subparsers(dest="action", metavar="acción", required=True)
    for name, text in (
        ("show", "Enseña los mínimos, y lo que vale para el proyecto si se dice."),
        ("set", "Sustituye los mínimos de la organización o, con --project, los de un proyecto."),
        ("clear", "Quita los mínimos de la organización o de un proyecto."),
    ):
        act = acts.add_parser(name, help=text, description=text, allow_abbrev=False)
        act.add_argument("--project", metavar="PROYECTO")
        if name == "set":
            text = "solo este destino, como nube/llama-3.3-70b; se repite. Sin él, todos"
            act.add_argument("--model", action="append", metavar="PROVEEDOR/MODELO", help=text)
            act.add_argument("--local", action="store_true", help="solo proveedores locales")
            text = "tope de salida por petición, en tokens"
            act.add_argument("--max-output", type=int, metavar="TOKENS", help=text)
    hooks = order("webhook", "Adónde se avisa al llegar a un umbral de un presupuesto.")
    steps_ = hooks.add_subparsers(dest="action", metavar="acción", required=True)
    put = steps_.add_parser("set", help="Pone o cambia la dirección y escribe el secreto nuevo.")
    put.add_argument("url", metavar="dirección", help="https://…; la red propia, si se autoriza")
    steps_.add_parser("show", help="Enseña la dirección. El secreto no se vuelve a enseñar.")
    steps_.add_parser("remove", help="Quita el webhook. Los avisos se siguen anotando.")
    order("prices", "Precios por millón de tokens, con su origen y desde cuándo valen.")
    people = order("members", "Roles de las cuentas en la organización: admin, developer o viewer.")
    tasks = people.add_subparsers(dest="action", metavar="acción", required=True)

    def task(name: str, text: str) -> argparse.ArgumentParser:
        return tasks.add_parser(name, help=text, description=text, allow_abbrev=False)

    task("list", "Enseña cada cuenta con su rol.")
    given = task("grant", "Da o cambia el rol de una cuenta que ya existe.")
    given.add_argument("email", metavar="correo")
    given.add_argument("role", metavar="rol", choices=("admin", "developer", "viewer"))
    taken = task("revoke", "Quita su rol a una cuenta: deja de ver la organización.")
    taken.add_argument("email", metavar="correo")
    return parser


def _run(options: argparse.Namespace) -> int:
    match options.order:
        case "migrate":
            _migrate()
        case "setup-code":
            _setup_code()
        case "create-owner":
            _create_owner(options.email, options.name, options.password_file)
        case "recover-owner":
            _recover_owner(options.email, options.password_file)
        case "rotate-master-key":
            _rotate_master_key()
        case "backup":
            _backup(options.destination)
        case "restore":
            _restore(options.source, options.key)
        case "apply":
            _apply(options.file)
        case "doctor":
            return _doctor(as_json=options.json)
        case "audit":
            _audit()
        case "usage":
            _usage(options.days, options.by, each=options.each, as_json=options.json)
        case "serve":
            _serve(options.host, options.port, migrate=options.migrate, role=options.role)
        case "health":
            return _health(options.port)
        case "keys":
            match options.action:
                case "create":
                    _create_key(
                        options.name,
                        options.alias,
                        options.days,
                        local=options.local,
                        per_minute=options.per_minute,
                        at_once=options.at_once,
                        project=options.project,
                    )
                case "list":
                    _list_keys()
                case "revoke":
                    _revoke_key(options.identifier)
        case "budgets":
            _budgets(
                options.action,
                getattr(options, "amount", ""),
                getattr(options, "currency", ""),
                getattr(options, "project", None),
                getattr(options, "key", None),
                getattr(options, "alert", None),
            )
        case "policy":
            _policy(
                options.action,
                options.project,
                getattr(options, "model", None),
                local=getattr(options, "local", False),
                max_output=getattr(options, "max_output", None),
            )
        case "webhook":
            _webhook(options.action, getattr(options, "url", ""))
        case "prices":
            _prices()
        case "orgs":
            _orgs(options.action, getattr(options, "slug", ""), getattr(options, "name", ""))
        case "projects":
            _projects(options.action, getattr(options, "slug", ""), getattr(options, "name", ""))
        case "members":
            _members(options.action, getattr(options, "email", ""), getattr(options, "role", ""))
        case "alias":
            match options.action:
                case "revisions":
                    _revisions(options.name)
                case "use":
                    _use_revision(options.name, options.revision)
    return 0


def _guide(*, compose: bool) -> int:
    from installation.guide import compose as compose_file
    from installation.guide import manual

    # En UTF-8 siempre: el manual lleva acentos, y la consola de Windows no los escribiría.
    sys.stdout.flush()
    sys.stdout.buffer.write((compose_file() if compose else manual()).encode())
    sys.stdout.buffer.flush()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    options = parser.parse_args(argv)
    if options.order is None:
        parser.print_help()
        return 0
    if options.order == "guide":
        # Sin configuración ni base: se pide antes de instalar nada.
        return _guide(compose=options.compose)
    if os.name == "posix":
        # La base guarda sesiones y huellas de contraseñas: nadie más en el servidor la lee.
        os.umask(0o077)

    from core.settings import ConfigurationError

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        import django

        django.setup()
    except ConfigurationError as error:
        if options.order == "doctor":
            return _tell([_not_configured(error)], as_json=options.json)
        return _fail(str(error), _code(error))

    from django.core.exceptions import ValidationError
    from django.db import OperationalError, ProgrammingError

    from access.services import AccessError
    from audit.services import Actor, acting
    from catalog.services import CatalogError
    from installation.services import InstallationError
    from tenancy.services import TenancyError
    from usage.budgets import BudgetError
    from usage.services import UsageError

    global _chosen
    _chosen = options.org
    known = (
        Mistake,
        ConfigurationError,
        AccessError,
        CatalogError,
        InstallationError,
        UsageError,
        TenancyError,
        BudgetError,
    )
    try:
        with acting(Actor.TERMINAL):
            return _run(options)
    except known as error:
        return _fail(str(error), _code(error))
    except ValidationError as error:
        return _fail(" ".join(error.messages), _code(error))
    except (OperationalError, ProgrammingError) as error:
        # Sin el mensaje original: puede llevar el servidor y el usuario de la base.
        return _fail("la base de datos no responde o le falta «kronllm migrate»", _code(error))


def _fail(message: str, code: str) -> int:
    print(f"kronllm: [{code}] {message}", file=sys.stderr)
    return 1
