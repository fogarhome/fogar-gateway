"""El catálogo de permisos de los roles: completo, y con los de serie da lo mismo que decide el nivel."""

from itertools import product

import pytest

from fogar_gateway.services.authz import ACTIONS, Actor, safe_authorize, usable_levels
from fogar_gateway.services.authz.permissions import (
    ALL,
    BASE,
    BY_ID,
    MEMBER_DEFAULT,
    PERMISSIONS,
    actions_of,
    held,
    scopes_of,
    usable,
    valid,
)
from fogar_gateway.services.authz.registry import NEVER
from fogar_gateway.services.scopes import ALL_SCOPES, HA_BRIDGE, scope_cap


def person(role="member", permissions=None, scopes=None):
    actions = None if permissions is None else actions_of(permissions)
    cap = scope_cap("u", role) if permissions is None else scopes_of(permissions)
    return Actor("person", role, "home", "u", "d", cap if scopes is None else scopes & cap, "http", "t",
                 actions=actions)


def can(actor):
    return {a.id for a in ACTIONS.values() if a.id not in NEVER and safe_authorize(actor, a).effect != "deny"}


def test_every_action_is_in_a_permission_or_is_left_out_on_purpose():
    """Una acción nueva sin clasificar no llegaría a ningún rol propio sin que nadie se enterase."""
    given = set().union(*(p.actions for p in PERMISSIONS))
    assert given | BASE | NEVER == set(ACTIONS)
    assert not given & BASE and not (given | BASE) & NEVER


def test_the_whole_catalog_is_what_an_admin_can():
    assert can(person("admin", ALL)) == can(person("admin"))
    assert usable_levels(person("admin", ALL)) == usable_levels(person("admin"))
    assert scopes_of(ALL) == scope_cap("u", "admin")


def test_the_member_bundle_is_what_a_member_can():
    # Las que hoy un miembro tiene por nivel, pero su aparato nunca abre (piden `home:read` o `home:announce`).
    closed = {"announce.say", "home.devices.read", "system.state.read", "system.services.read"}
    assert can(person()) - can(person("member", MEMBER_DEFAULT)) == closed
    assert can(person("member", MEMBER_DEFAULT)) <= can(person())


def every_role():
    for bits in product((False, True), repeat=len(PERMISSIONS)):
        chosen = frozenset(p.id for p, on in zip(PERMISSIONS, bits, strict=True) if on)
        if valid(chosen):
            yield chosen


def test_a_role_holds_exactly_what_it_was_given():
    roles = list(every_role())
    assert len(roles) > 300
    for chosen in roles:
        who = person("member", chosen)
        assert held(who) == chosen
        assert set(usable(who)) == chosen
        assert can(who) <= actions_of(chosen)
        assert HA_BRIDGE not in scopes_of(chosen)


@pytest.mark.parametrize("bad", [{"house.open"}, {"house.open", "house.control"}, {"nada"}, {"roles"}])
def test_a_permission_comes_with_the_one_it_needs(bad):
    assert not valid(bad)


def test_what_a_device_did_not_ask_for_is_not_usable():
    assert usable(person("admin", scopes=frozenset({"conversations:read", "conversations:write"}))) == ["chat"]
    assert set(usable(person())) == MEMBER_DEFAULT
    assert held(Actor("unknown", "admin", "home", None, "d", ALL_SCOPES, "http", "t")) == MEMBER_DEFAULT
    assert all(p.requires is None or p.requires in BY_ID for p in PERMISSIONS)
