"""La credencial de una persona (su contraseña, la llave de un aparato suyo) solo la fija o la recibe
ella misma o la máquina: una regla en `authorize` para las acciones de `registry.CREDENTIAL`.

Este test vigila que ningún código nuevo la salte: cada función que escribe una contraseña o una
llave, o que devuelve una llave, está en `SITES` con su porqué. Una nueva lo rompe hasta que alguien
decide si su acción va en `CREDENTIAL`."""

import ast
from pathlib import Path

import pytest

from fogar_gateway.services.authz import ACTIONS, Actor, Resource, safe_authorize
from fogar_gateway.services.authz.permissions import ALL, actions_of
from fogar_gateway.services.authz.registry import CREDENTIAL
from fogar_gateway.services.scopes import ALL_SCOPES

SRC = Path(__file__).resolve().parents[2] / "src" / "fogar_gateway"

SITES = {
    "api/home_routes.py::_create": "alta de una persona: su contraseña es provisional",
    "api/home_routes.py::set_password": "home.users.password.set (CREDENTIAL)",
    "api/home_routes.py::rotate_client_key": "home.devices.rotate_key (CREDENTIAL)",
    "api/home_routes.py::create_client_record": "la ayuda común; quien la llama está en esta lista",
    "api/home_routes.py::create_client": "alta de un aparato del hogar: `ClientCreate` no lleva persona",
    "api/home_routes.py::retire_client": "una llave que nadie conoce",
    "api/pairing_routes.py::_bring_back": "solo aparatos del hogar (`_returning`)",
    "api/pairing_routes.py::create": "canje de un código: un aparato del hogar",
    "api/auth_routes.py::login": "la propia persona, con su contraseña",
    "api/auth_routes.py::_choose": "la propia persona, al entrar con la provisional",
    "api/auth_routes.py::_set_own_password": "la propia persona, con su contraseña actual",
    "models/admin_schemas.py::from_record": "la respuesta de quien acaba de crear o rotar la llave",
    "cli/clients.py::add": "la CLI (la máquina) importa la llave de un aparato del hogar",
    "services/db_client.py::_lookup": "lee la fila del aparato: no escribe nada",
}
_WRITES = {"password_hash", "key_hash", "client_key"}


def _sites() -> set[str]:
    found: set[str] = set()

    def visit(node: ast.AST, path: str, func: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else func
            hit = (
                isinstance(child, ast.Assign | ast.AugAssign | ast.AnnAssign)
                and any(isinstance(t, ast.Attribute) and t.attr in _WRITES
                        for target in (child.targets if isinstance(child, ast.Assign) else [child.target])
                        for t in (target.elts if isinstance(target, ast.Tuple) else [target]))
            ) or (isinstance(child, ast.keyword) and child.arg in _WRITES) or (
                isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                and child.func.id == "create_client_record"
            ) or (
                isinstance(child, ast.Subscript) and isinstance(child.ctx, ast.Store)
                and isinstance(child.slice, ast.Constant) and child.slice.value in _WRITES
            )
            if hit and name is not None:
                found.add(f"{path}::{name}")
            visit(child, path, name)

    for file in SRC.rglob("*.py"):
        visit(ast.parse(file.read_text(encoding="utf-8")), file.relative_to(SRC).as_posix(), None)
    return found


def test_every_function_that_sets_or_returns_a_credential_is_known():
    found = _sites()
    assert found - SITES.keys() == set(), (
        "Escribe o devuelve una contraseña o una llave: si puede ser la de otra persona, su acción va en "
        "`registry.CREDENTIAL`; luego, añádela a SITES con el porqué."
    )
    assert SITES.keys() - found == set(), "ya no escribe ninguna: quítala de SITES"


def test_the_credential_actions_exist():
    assert CREDENTIAL and set(CREDENTIAL) <= set(ACTIONS)


def _person(role: str, actions=None) -> Actor:
    return Actor("person", role, "home", "yo", "mi-movil", ALL_SCOPES, "http", "t", actions=actions)


ACTORS = {
    "owner": _person("owner"),
    "admin": _person("admin"),
    "custom-all": _person("member", actions_of(ALL)),
}
OTHERS = {
    "person": Resource("person", "otra", owner=False),
    "owner-person": Resource("person", "otra", owner=True),
    "device": Resource("device", "su-movil", owner=False, person="otra"),
}


@pytest.mark.parametrize("action", sorted(CREDENTIAL))
@pytest.mark.parametrize("actor", list(ACTORS))
@pytest.mark.parametrize("target", list(OTHERS))
def test_nobody_but_the_machine_sets_or_gets_someone_elses_credential(action, actor, target):
    decision = safe_authorize(ACTORS[actor], ACTIONS[action], OTHERS[target])
    assert (decision.effect, decision.reason) in (("deny", "others_credential"), ("deny", "owner_required"))
    machine = Actor("system", "owner", None, None, None, ALL_SCOPES, "cli", "t")
    assert safe_authorize(machine, ACTIONS[action], OTHERS[target]).effect == "allow"


def test_ones_own_device_and_the_households_are_not_someone_elses():
    admin, action = ACTORS["admin"], ACTIONS["home.devices.rotate_key"]
    for device in (Resource("device", "mi-movil", owner=False, person="yo"),
                   Resource("device", "salon", owner=False, person=None)):
        assert safe_authorize(admin, action, device).effect == "allow"


@pytest.mark.parametrize("actor", list(ACTORS))
def test_not_even_ones_own_password_is_set_without_the_current_one(actor):
    """La propia se cambia con la actual (`self.password.set`): un token robado no se queda la cuenta."""
    me = ACTORS[actor].user_id
    decision = safe_authorize(ACTORS[actor], ACTIONS["home.users.password.set"], Resource("person", me, owner=False))
    assert (decision.effect, decision.reason) == ("deny", "others_credential")
