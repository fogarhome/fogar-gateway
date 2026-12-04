"""Lo que cada punto de entrada declara a la prueba de inventario (`tests/unit/test_authz_inventory.py`).

Un punto de entrada lleva `fn.authz = (tipo, acciones)`: `gate` protege (`require`, `decides`,
`declares`), `filter` solo recorta lo que se ve (`sees`, un publicador) y `public` es la marca
explícita de lo que no pide autorización. Una ruta, un WebSocket o un publicador de eventos que no
declare nada rompe la prueba."""

from collections.abc import Callable
from typing import Any

from fogar_gateway.services.authz.model import Action

# Los publicadores de eventos (deciden a quién llega lo que publican) que han declarado sus acciones.
PUBLISHERS: list[Callable[..., Any]] = []


def declare(fn: Callable[..., Any], kind: str, *actions: Action) -> None:
    fn.authz = (kind, actions)  # type: ignore[attr-defined]


def publishes[F: Callable[..., Any]](*actions: Action) -> Callable[[F], F]:
    """Marca un publicador de eventos con las acciones que debe poder usar quien los recibe."""

    def mark(fn: F) -> F:
        declare(fn, "filter", *actions)
        PUBLISHERS.append(fn)
        return fn

    return mark
