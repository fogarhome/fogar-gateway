"""Inventario de puntos de entrada (ADR de autorización, §2.5): recorre todas las rutas de la app, los
WebSocket y los publicadores de eventos, y dice cuáles no declaran una acción que los proteja.

Una ruta está declarada si lleva un *gate* (`require`/`declares`: protege) o la marca
`PUBLIC`. Un *filtro* (`sees`) solo recorta lo que ve: no cuenta. Un publicador de eventos declara
con `@publishes(...)` las acciones que debe poder usar quien recibe lo que publica. Un WebSocket
decide con `authorize` en su handshake y lo declara con `declares`. `STRICT`: un punto de entrada
nuevo sin acción ni marca pública rompe este test (con `STRICT = False` solo informa:
`pytest -s tests/unit/test_authz_inventory.py`)."""

import importlib
import inspect
import pkgutil
from collections import Counter

from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, APIWebSocketRoute

import fogar_gateway.api.deps
import fogar_gateway.services
from fogar_gateway.api.deps import PUBLIC, require, sees
from fogar_gateway.main import app
from fogar_gateway.services.authz import ACTIONS
from fogar_gateway.services.authz.declare import PUBLISHERS

STRICT = True

# Públicos a propósito: sin autorización (salud, identidad del gateway, emparejar, iniciar sesión,
# la web). Si esta lista cambia, que sea una decisión con su revisión.
PUBLIC_ROUTES = {
    "GET /healthz", "GET /ready", "GET /.well-known/fogar-gateway", "POST /pair",
    "POST /auth/login", "GET /{path:path}",
}
# Publicadores que ya van dirigidos a un destinatario o no llevan datos del hogar: no deciden a
# quién llega nada (el motivo, al lado).
EXEMPT_PUBLISHERS = {
    "fogar_gateway.services.events.DeviceEvents.publish": "ya va a un solo aparato, elegido antes",
    "fogar_gateway.services.events.DeviceEvents.publish_live": "ya va a un solo aparato",
    "fogar_gateway.services.tools.calls._LiveDevice.publish_live": "protocolo: lo implementa DeviceEvents",
    "fogar_gateway.services.approvals._Channel.publish_approval": (
        "protocolo: lo implementa ConversationChannel"
    ),
    "fogar_gateway.services.openclaw.registry.ClientRegistry.broadcast_status": (
        "el estado de un servicio a las sesiones propias de /ws/stream: sin datos del hogar"
    ),
}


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
    """Las acciones que protegen la ruta (gates) o `"public"`; un filtro no cuenta."""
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


def inventory(routes=None) -> dict[str, list]:
    """`MÉTODO ruta` o `WS ruta` → lo que declara (vacío = sin declarar)."""
    out: dict[str, list] = {}
    for prefix, route in _flatten(app.routes if routes is None else routes):
        path = prefix + getattr(route, "path", "?")
        if isinstance(route, APIRoute):
            names = [f"{m} {path}" for m in sorted(route.methods - {"HEAD", "OPTIONS"})]
            actions = _declared(route.dependant)
        elif isinstance(route, APIWebSocketRoute):
            names, actions = [f"WS {path}"], _declared(route.dependant)
        else:  # montajes y rutas sueltas (la web estática)
            names, actions = [f"{type(route).__name__} {path}"], []
        for name in names:
            out[name] = actions
    return out


def _publishers():
    """Todo lo público que se llama `publish*`/`broadcast*` en `services/` (funciones y métodos)."""
    for info in pkgutil.walk_packages(fogar_gateway.services.__path__, "fogar_gateway.services."):
        if info.name.startswith("fogar_gateway.services.authz"):
            continue  # la propia capa (`publishes` es el decorador, no un publicador)
        module = importlib.import_module(info.name)
        for name, obj in vars(module).items():
            if inspect.isfunction(obj) and obj.__module__ == module.__name__:
                if name.startswith(("publish", "broadcast")):
                    yield f"{module.__name__}.{name}", obj
            elif inspect.isclass(obj) and obj.__module__ == module.__name__:
                for member, fn in vars(obj).items():
                    if inspect.isfunction(fn) and member.startswith(("publish", "broadcast")):
                        yield f"{module.__name__}.{name}.{member}", fn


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
    found = inventory()
    declared = {n: a for n, a in found.items() if a}
    undeclared = sorted(n for n, a in found.items() if not a)
    by_action = Counter(
        "public" if a == "public" else a.id for actions in declared.values() for a in actions
    )
    print(f"\nINVENTARIO authz: {len(declared)} con acción o pública, {len(undeclared)} sin ella")
    for key, count in sorted(by_action.items()):
        print(f"  {key}: {count}")
    for name in undeclared:
        print("   - sin acción:", name)
    assert declared, "las rutas deben declarar su acción"
    if STRICT:
        assert undeclared == [], f"rutas sin acción ni marca pública: {undeclared}"


def test_only_the_expected_routes_are_public():
    public = {n for n, a in inventory().items() if "public" in a}
    assert public == PUBLIC_ROUTES  # una ruta nueva sin permiso no se cuela como pública


def test_a_public_route_has_no_gate_and_a_gated_one_is_not_public():
    for name, actions in inventory().items():
        assert not ("public" in actions and len(actions) > 1), name  # o una cosa o la otra


def test_routes_protect_themselves_with_the_one_gate_helper():
    # `gate("accion.id")` es el único modo: ni `Depends(require(...))` suelto ni un `_manage`/`_gate` por módulo.
    import re
    from pathlib import Path

    api = Path(inspect.getfile(fogar_gateway.api.deps)).parent
    for path in api.glob("*.py"):
        text = path.read_text()
        if path.name != "deps.py":
            assert "Depends(require(" not in text, path.name
        assert not re.search(r"def (_manage|_gate)\(", text), path.name


def test_a_filter_alone_does_not_protect_a_route():
    # `sees` solo recorta lo que se ve: una ruta con solo un filtro sigue sin protección.
    mini = FastAPI()
    router = APIRouter()
    read = ACTIONS["system.state.read"]

    @router.get("/solo-filtro")
    def only_filter(_: bool = Depends(sees(read))): ...

    @router.get("/con-gate")
    def gated(_: object = Depends(require(read))): ...

    @router.get("/publica", dependencies=[PUBLIC])
    def public(): ...

    @router.get("/nada")
    def nothing(): ...

    mini.include_router(router)
    found = inventory(mini.routes)
    assert found["GET /solo-filtro"] == [] and found["GET /nada"] == []
    assert found["GET /con-gate"] == [read] and found["GET /publica"] == ["public"]


def test_every_event_publisher_declares_its_action():
    # Quien decide a quién llega un evento (`publish*`/`broadcast*` de `services/`) declara qué
    # acción debe poder usar el destinatario; si no, está en la lista de excepciones con su motivo.
    seen = dict(_publishers())
    missing = sorted(
        name for name, fn in seen.items()
        if not getattr(fn, "authz", None) and name not in EXEMPT_PUBLISHERS
    )
    assert missing == [], f"publicadores sin `@publishes(...)` ni excepción: {missing}"
    assert set(EXEMPT_PUBLISHERS) <= set(seen), "una excepción de publicador ya no existe: quítala"
    for fn in PUBLISHERS:
        _kind, actions = fn.authz
        assert actions and all(ACTIONS.get(a.id) == a for a in actions), fn
