from collections.abc import Iterator

import pytest
import upstream as simulated


@pytest.fixture
def upstream() -> Iterator[simulated.Upstream]:
    """Un proveedor simulado, nuevo para cada prueba."""
    with simulated.running() as server:
        yield server
