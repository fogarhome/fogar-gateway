"""`fogar-gw roles` y dar un rol con `fogar-gw users`."""

import pytest

from tests.fakes.cli_api import FakeApi
from tests.unit.test_cli_users import ANA, LIST, run

ROLES = {
    "permissions": [{"id": p, "label": p, "requires": None} for p in ("chat", "audit", "house.view")],
    "roles": [
        {"id": "member", "name": "Miembro", "builtin": True, "adjusted": True, "permissions": ["chat"], "people": 1},
        {"id": "r-1", "name": "Equipo", "builtin": False, "adjusted": False,
         "permissions": ["chat", "audit", "house.view"], "people": 0},
    ],
}
READ = {("GET", "/home/roles"): ROLES}


def test_list(use_api):
    use_api(FakeApi(READ))
    r = run("roles", "list")
    assert r.exit_code == 0, r.output
    assert "Miembro (ajustado)" in r.output and "todo" in r.output


def test_add_from_another_and_edit_by_name(use_api):
    done = ROLES["roles"][1]
    fake = use_api(FakeApi({**READ, ("POST", "/home/roles"): done, ("PATCH", "/home/roles/r-1"): done}))
    assert run("roles", "add", "Nuevo", "--from", "equipo", "--deny", "audit").exit_code == 0
    assert fake.calls[-1] == ("POST", "/home/roles", {"name": "Nuevo", "permissions": ["chat", "house.view"]})
    assert run("roles", "edit", "EQUIPO", "--deny", "audit").exit_code == 0
    assert fake.calls[-1] == ("PATCH", "/home/roles/r-1", {"permissions": ["chat", "house.view"]})
    assert run("roles", "add", "Nada").exit_code == 2
    assert run("roles", "edit", "Equipo").exit_code == 2


def test_remove_asks_first(use_api):
    fake = use_api(FakeApi({**READ, ("DELETE", "/home/roles/r-1"): None}))
    assert run("--yes", "roles", "remove", "Equipo").exit_code == 0
    assert fake.calls[-1][:2] == ("DELETE", "/home/roles/r-1")


@pytest.mark.parametrize(("given", "sent"), [
    ("Equipo", {"role": "member", "role_id": "r-1"}),
    ("member", {"role": "member", "role_id": None}),
    ("miembro", {"role": "member", "role_id": None}),
    ("admin", {"role": "admin"}),
])
def test_give_a_role(use_api, given, sent):
    fake = use_api(FakeApi({**LIST, **READ, ("PATCH", "/home/users/u-ana"): ANA}))
    assert run("users", "edit", "ana", "--role", given).exit_code == 0
    assert fake.calls[-1] == ("PATCH", "/home/users/u-ana", sent)
