"""Inventario de puntos de entrada (ADR de autorización, §2.5): recorre todas las rutas de la app y
los WebSocket y dice cuáles no declaran una acción que las proteja.

Una ruta está declarada si lleva un *gate* (`require`/`decides`: protege) o la marca `PUBLIC`. Un
*filtro* (`sees`) solo recorta lo que ve: no cuenta. Un WebSocket decide con `authorize` en su
handshake y lo declara con `declares`. `STRICT`: una ruta nueva sin acción ni marca pública rompe
este test (con `STRICT = False` solo informa: `pytest -s tests/unit/test_authz_inventory.py`)."""

from collections import Counter

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, APIWebSocketRoute

from fogar_gateway.main import app
from fogar_gateway.services.authz import ACTIONS

STRICT = False


def _declarations(dependant: Dependant) -> list[tuple[str, tuple]]:
    """Las declaraciones `(tipo, acciones)` de una ruta, en cualquier punto de su árbol."""
    found = []
    for dep in dependant.dependencies:
        declared = getattr(dep.call, "authz", None)
        if declared is not None:
            found.append(declared)
        found += _declarations(dep)
    return found


def _declared(dependant: Dependant) -> list:
    """Las acciones que protegen la ruta (gates; una pública no tiene) o `"public"`."""
    found: list = []
    for kind, actions in _declarations(dependant):
        if kind == "public":
            found.append("public")
        elif kind == "gate":
            found += actions
    return found


def _flatten(routes, prefix=""):
    """Las rutas reales: FastAPI agrupa cada `include_router` en un `_IncludedRouter` (con su
    prefijo); se baja hasta las `APIRoute`/`APIWebSocketRoute` de verdad."""
    for route in routes:
        if hasattr(route, "original_router"):
            yield from _flatten(
                route.original_router.routes, prefix + route.include_context.prefix
            )
        else:
            yield prefix, route


def inventory() -> tuple[list[str], list[str]]:
    """(declaran acción, no la declaran): `MÉTODO ruta` o `WS ruta`."""
    declared, undeclared = [], []
    for prefix, route in _flatten(app.routes):
        path = prefix + getattr(route, "path", "?")
        if isinstance(route, APIRoute):
            names = [f"{m} {path}" for m in sorted(route.methods - {"HEAD", "OPTIONS"})]
            actions = _declared(route.dependant)
        elif isinstance(route, APIWebSocketRoute):
            names, actions = [f"WS {path}"], _declared(route.dependant)
        else:  # montajes y rutas sueltas (la web estática)
            names, actions = [f"{type(route).__name__} {path}"], []
        (declared if actions else undeclared).extend(names)
    return declared, undeclared


def test_fastapi_internal_structure_is_the_one_flatten_expects():
    # `_flatten` usa `original_router`/`include_context` de FastAPI (interno): si una versión lo
    # cambia, que falle aquí con el motivo y no como un inventario vacío.
    included = [r for r in app.routes if hasattr(r, "original_router")]
    assert included and all(hasattr(r, "include_context") for r in included), (
        "FastAPI cambió su estructura interna de `include_router` (`original_router` / "
        "`include_context`): hay que adaptar `_flatten` en tests/unit/test_authz_inventory.py"
    )


def test_declared_actions_are_in_the_registry():
    for _, route in _flatten(app.routes):
        if isinstance(route, APIRoute | APIWebSocketRoute):
            for _kind, actions in _declarations(route.dependant):
                for action in actions:
                    assert ACTIONS.get(action.id) == action, (route, action)


def test_inventory_report():
    declared, undeclared = inventory()
    by_prefix = Counter("/" + n.split(" ", 1)[1].split("/")[1] for n in undeclared)
    print(f"\nINVENTARIO authz: {len(declared)} con acción, {len(undeclared)} sin acción")
    print("  con acción:", ", ".join(sorted(declared)))
    print("  sin acción (por familia):", dict(sorted(by_prefix.items())))
    for name in sorted(undeclared):
        print("   -", name)
    assert declared, "las rutas de la PR 1 (A5) deben declarar su acción"
    if STRICT:
        assert undeclared == [], f"rutas sin acción ni marca pública: {undeclared}"
