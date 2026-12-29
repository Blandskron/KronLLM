"""Cuánto costó una petición con un precio (T4-04). Puro. Sin datos, ``None``: nunca cero."""

from catalog.models import PriceVersion

MILLION = 1_000_000


def _part(tokens: int, price: int | None) -> int | None:
    if tokens == 0:
        return 0
    if price is None:
        return None
    # Hacia arriba: mejor un nanocéntimo de más que dar por gratis lo que no lo fue.
    return -(-tokens * price // MILLION)


def cost(
    price: PriceVersion,
    kind: str,
    *,
    input: int | None,
    cache_read: int | None,
    cache_write: int | None,
    output: int | None,
) -> int | None:
    """En milmillonésimas de la moneda del precio.

    La entrada incluye la caché. Si el proveedor no informa la caché, toda la entrada se cobra a
    precio de entrada. Un embedding no tiene salida.
    """
    if output is None and kind == "embeddings":
        output = 0
    if input is None or output is None:
        return None
    read, written = cache_read or 0, cache_write or 0
    plain = input - read - written
    if plain < 0:
        return None
    parts = (
        _part(plain, price.input),
        _part(read, price.cache_read),
        _part(written, price.cache_write),
        _part(output, price.output),
    )
    if any(part is None for part in parts):
        return None
    return sum(part for part in parts if part is not None)
