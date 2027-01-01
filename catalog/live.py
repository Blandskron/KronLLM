"""Adónde lleva cada alias, con su credencial ya abierta: lo que el servidor tiene en memoria."""

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from django.db.models import F

from catalog.models import Alias, Destination, Provider
from catalog.services import cipher, place
from core.boundary import Boundary
from core.cipher import CannotOpen, Cipher, Place, UnknownKey
from core.master_key import MasterKeyError
from core.secret import Secret
from providers.adapter import Adapter, Target
from providers.capabilities import UNKNOWN, Capabilities, cataloged
from providers.profiles import PROFILES


@dataclass(frozen=True)
class Route:
    """Un destino de un alias: lo que hace falta para enviarle una petición."""

    alias: str
    created: int
    # Su nombre y el del modelo allí. Para anotar a quién se pidió.
    provider: str
    model: str
    # Si lo enviado sale de la red propia (ADR-10).
    boundary: Boundary
    adapter: Adapter
    # ``None`` si su credencial no se puede abrir. Las demás rutas siguen funcionando.
    target: Target | None
    capabilities: Capabilities = UNKNOWN
    priority: int = 1
    weight: int = 1
    # T3-04: lo que se le puede enviar. ``None`` es sin límite.
    per_minute: int | None = None
    at_once: int | None = None


@dataclass(frozen=True)
class Aliased:
    """Un alias y los destinos de su revisión en uso (T3-01)."""

    alias: str
    created: int
    routes: tuple[Route, ...]
    # ADR-09: si puede probar otro destino tras un fallo que pudo cobrarse.
    retry_uncertain: bool = False


class Routes:
    """Inmutable. Se pregunta siempre con la organización de quien llama."""

    def __init__(self, known: Mapping[tuple[UUID, str], Aliased]) -> None:
        self._known = known

    def find(self, organization_id: UUID, alias: str) -> Aliased | None:
        return self._known.get((organization_id, alias))

    def of(self, organization_id: UUID) -> list[Aliased]:
        return [found for (owner, _), found in self._known.items() if owner == organization_id]


class Reader:
    """Lee las rutas. Recuerda las credenciales abiertas mientras no cambien.

    Así, un servidor en marcha no depende de volver a leer la clave maestra.
    """

    def __init__(self) -> None:
        self._opened: dict[tuple[str, Place], Secret[str]] = {}

    def read(self) -> Routes:
        try:
            return self._read(final=False)
        except UnknownKey:
            # Una rotación terminó entre leer la base y leer la clave: ahora ya coinciden.
            return self._read(final=True)

    def _read(self, *, final: bool) -> Routes:
        rows = list(
            Destination.objects.across_organizations()
            .filter(revision__number=F("revision__alias__revision"))
            .select_related("revision__alias", "provider__credential")
            .order_by("revision__alias__name", "priority", "provider__name", "model")
        )
        opened: dict[tuple[str, Place], Secret[str]] = {}
        # Después de la base: una rotación guarda la clave nueva antes de usarla.
        current: Cipher | None = None
        found: dict[tuple[UUID, str], list[Route]] = {}
        created: dict[tuple[UUID, str], int] = {}
        uncertain: dict[tuple[UUID, str], bool] = {}
        for row in rows:
            alias: Alias = row.revision.alias
            provider: Provider = row.provider
            where = (alias.organization_id, alias.name)
            created[where] = int(alias.created_at.timestamp())
            uncertain[where] = row.revision.retry_uncertain
            found.setdefault(where, [])
            if (profile := PROFILES.get(provider.kind)) is None:
                continue  # lo creó una versión más nueva
            credential, usable = None, True
            if (stored := getattr(provider, "credential", None)) is not None:
                key = (stored.sealed, place(provider))
                try:
                    if (credential := self._opened.get(key) or opened.get(key)) is None:
                        current = current or cipher()
                        credential = current.open(*key)
                    opened[key] = credential
                except UnknownKey:
                    if not final:
                        raise
                    usable = False
                except CannotOpen, MasterKeyError:
                    usable = False
            found[where].append(
                Route(
                    alias.name,
                    created[where],
                    provider.name,
                    row.model,
                    Boundary(provider.boundary),
                    profile.adapter,
                    Target(provider.base_url, row.model, credential) if usable else None,
                    Capabilities(row.capabilities, cataloged(provider.kind, row.model)),
                    row.priority,
                    row.weight,
                    row.per_minute,
                    row.at_once,
                )
            )
        self._opened = opened
        known = {
            where: Aliased(where[1], created[where], tuple(routes), uncertain[where])
            for where, routes in found.items()
            if routes
        }
        return Routes(known)
