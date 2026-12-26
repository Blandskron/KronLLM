"""La orden ``kronllm``: preparar la instancia. El servidor llega con el plano de datos."""

import argparse
import getpass
import os
import sys
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path


class Mistake(Exception):
    """Algo que debe corregir quien escribe la orden."""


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


def _parser() -> argparse.ArgumentParser:
    # Con abreviaturas, «--password X» valdría por «--password-file X».
    parser = argparse.ArgumentParser(
        prog="kronllm", description="KronLLM by BLANDSKRON", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"kronllm {version('kronllm')}")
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
    return parser


def _run(options: argparse.Namespace) -> None:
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    options = parser.parse_args(argv)
    if options.order is None:
        parser.print_help()
        return 0
    if os.name == "posix":
        # La base guarda sesiones y huellas de contraseñas: nadie más en el servidor la lee.
        os.umask(0o077)

    from core.settings import ConfigurationError

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        import django

        django.setup()
    except ConfigurationError as error:
        return _fail(str(error))

    from django.core.exceptions import ValidationError
    from django.db import OperationalError, ProgrammingError

    from access.services import AccessError
    from catalog.services import CatalogError
    from installation.services import InstallationError

    try:
        _run(options)
    except (Mistake, ConfigurationError, AccessError, CatalogError, InstallationError) as error:
        return _fail(str(error))
    except ValidationError as error:
        return _fail(" ".join(error.messages))
    except OperationalError, ProgrammingError:
        # Sin el mensaje original: puede llevar el servidor y el usuario de la base.
        return _fail("la base de datos no responde o le falta «kronllm migrate»")
    return 0


def _fail(message: str) -> int:
    print(f"kronllm: {message}", file=sys.stderr)
    return 1
