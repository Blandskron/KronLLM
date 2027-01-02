"""Probar que un proveedor responde y acepta la credencial, sin gastar nada."""

import asyncio
from dataclasses import dataclass
from enum import StrEnum

from django.conf import settings

from catalog.services import MODEL, find_provider, open_credential
from core.net import Blocked, NetworkError, NotConnected, Outbound, Request, Timeouts, Unsafe
from providers.profiles import PROFILES, Profile, list_models
from tenancy.models import Organization

TIMEOUTS = Timeouts(connect=5, idle=15)
TOTAL = 30
MAX_LIST = 4 * 1024 * 1024


class Outcome(StrEnum):
    """Qué hay que mirar. Son estables: los leerá un programa."""

    OK = "ok"
    CREDENTIAL = "credential"
    ADDRESS = "address"
    UNREACHABLE = "unreachable"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Connection:
    outcome: Outcome
    # Se puede enseñar: no lleva nada de lo que escribió el proveedor.
    detail: str
    models: frozenset[str] = frozenset()


def check_connection(organization: Organization, name: str) -> Connection:
    """Pide la lista de modelos. Solo se llama porque alguien lo pide, nunca al arrancar."""
    provider = find_provider(organization, name)
    credential = open_credential(provider)
    profile = PROFILES[provider.kind]
    request = list_models(profile, provider.base_url, credential)
    return asyncio.run(_ask(request, profile))


async def _ask(request: Request, profile: Profile) -> Connection:
    outbound = Outbound(settings.KRONLLM.private_providers, max_response=MAX_LIST)
    try:
        async with asyncio.timeout(TOTAL), outbound.send(request, TIMEOUTS) as reply:
            body = b"".join([part async for part in reply.body]) if reply.status == 200 else b""
            return _judge(reply.status, body, profile)
    except TimeoutError:
        return Connection(Outcome.UNAVAILABLE, f"no terminó de responder en {TOTAL} segundos")
    except (Blocked, Unsafe) as error:
        return Connection(Outcome.ADDRESS, str(error))
    except NotConnected as error:
        return Connection(Outcome.UNREACHABLE, str(error))
    except NetworkError as error:
        return Connection(Outcome.UNAVAILABLE, str(error))
    finally:
        await outbound.aclose()


def _judge(status: int, body: bytes, profile: Profile) -> Connection:
    match status:
        case 200 if (models := profile.models_reader(body)) is not None:
            known = frozenset(model for model in models if MODEL.fullmatch(model))
            return Connection(Outcome.OK, f"responde y ofrece {len(known)} modelos", known)
        case 200:
            return Connection(
                Outcome.ADDRESS, "responde, pero la lista de modelos no es válida o está incompleta"
            )
        case 401:
            return Connection(Outcome.CREDENTIAL, "rechaza la credencial, o la pide y no la hay")
        case 403:
            return Connection(Outcome.CREDENTIAL, "esa credencial no puede listar los modelos")
        case 404 | 405:
            hint = "no lista modelos ahí: revisa la dirección, que suele acabar en /v1"
            return Connection(Outcome.ADDRESS, hint)
        case 429:
            return Connection(Outcome.UNAVAILABLE, "limita las peticiones: prueba más tarde")
        case _:
            return Connection(Outcome.UNAVAILABLE, f"responde con el error {status}")
