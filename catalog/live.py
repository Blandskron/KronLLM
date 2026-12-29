"""Adónde lleva cada alias, con su credencial ya abierta: lo que el servidor tiene en memoria."""

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from catalog.models import Alias, Provider
from catalog.services import cipher, place
from core.boundary import Boundary
from core.cipher import CannotOpen, Cipher, Place, UnknownKey
from core.master_key import MasterKeyError
from core.secret import Secret
from providers.adapter import Adapter, Target
from providers.capabilities import UNKNOWN, Capabilities
from providers.profiles import PROFILES


@dataclass(frozen=True)
class Route:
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


class Routes:
    """Inmutable. Se pregunta siempre con la organización de quien llama."""

    def __init__(self, known: Mapping[tuple[UUID, str], Route]) -> None:
        self._known = known

    def find(self, organization_id: UUID, alias: str) -> Route | None:
        return self._known.get((organization_id, alias))

    def of(self, organization_id: UUID) -> list[Route]:
        return [route for (owner, _), route in self._known.items() if owner == organization_id]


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
            Alias.objects.across_organizations()
            .select_related("provider__credential")
            .order_by("name")
        )
        opened: dict[tuple[str, Place], Secret[str]] = {}
        # Después de la base: una rotación guarda la clave nueva antes de usarla.
        current: Cipher | None = None
        known: dict[tuple[UUID, str], Route] = {}
        for row in rows:
            provider: Provider = row.provider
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
            known[row.organization_id, row.name] = Route(
                row.name,
                int(row.created_at.timestamp()),
                provider.name,
                row.model,
                Boundary(provider.boundary),
                profile.adapter,
                Target(provider.base_url, row.model, credential) if usable else None,
                Capabilities(row.capabilities),
            )
        self._opened = opened
        return Routes(known)
