"""Permisos por aparato (#410): lo que incluye cada scope y el tope de cada aparato."""

from typing import get_args

from fogar_gateway.services.scopes import (
    ALL_SCOPES,
    DEFAULT_SCOPES,
    HOUSEHOLD_CAP,
    Scope,
    normalize_scopes,
    scope_cap,
)


def test_scope_type_and_all_scopes_agree():
    assert set(get_args(Scope)) == set(ALL_SCOPES)


def test_write_and_admin_include_their_read():
    assert normalize_scopes(["conversations:write"]) == DEFAULT_SCOPES
    assert normalize_scopes(["home:admin"]) == {"home:admin", "home:read", "home:control"}


def test_unknown_scopes_are_dropped():
    assert normalize_scopes(["home:root", "conversations:read"]) == {"conversations:read"}


def test_caps():
    assert scope_cap(None, None) == HOUSEHOLD_CAP  # del hogar: nunca home:admin
    assert "home:admin" not in HOUSEHOLD_CAP
    assert scope_cap("u", "owner") == scope_cap("u", "admin") == ALL_SCOPES - {"homeassistant:bridge"}
    assert scope_cap("u", "member") == DEFAULT_SCOPES | {"home:control", "tools:provide"}
    assert scope_cap("u", None) == frozenset()  # sin membresía, nada


def test_ha_bridge_only_for_household_ha_devices():
    from fogar_gateway.services.scopes import HA_BRIDGE, household_cap

    assert normalize_scopes(["homeassistant:bridge"]) == {HA_BRIDGE}  # sin implicaciones
    assert HA_BRIDGE in ALL_SCOPES
    assert scope_cap(None, None, "ha") == HOUSEHOLD_CAP | {HA_BRIDGE, "home:announce"}
    assert scope_cap(None, None, "screen") == HOUSEHOLD_CAP
    assert scope_cap(None, None) == HOUSEHOLD_CAP
    assert household_cap("ha") == HOUSEHOLD_CAP | {HA_BRIDGE, "home:announce"}
    assert household_cap(None) == HOUSEHOLD_CAP
    # una persona nunca, ni siquiera owner
    assert HA_BRIDGE not in scope_cap("u1", "owner", "ha")
    assert HA_BRIDGE not in scope_cap("u1", "admin", "ha")


def test_who_reaches_announce():
    # #471, #617: de los aparatos del hogar, solo uno `ha`; de las personas, quien administra
    from fogar_gateway.services.scopes import HOME_ANNOUNCE

    assert HOME_ANNOUNCE == "home:announce" and HOME_ANNOUNCE in ALL_SCOPES
    assert normalize_scopes([HOME_ANNOUNCE]) == {HOME_ANNOUNCE}  # sin implicaciones
    assert HOME_ANNOUNCE not in normalize_scopes(["home:admin"])  # admin no lo incluye
    assert HOME_ANNOUNCE in scope_cap(None, None, "ha")
    for client_type in (None, "screen", "voice", "tv"):
        assert HOME_ANNOUNCE not in scope_cap(None, None, client_type)
    assert HOME_ANNOUNCE in scope_cap("u1", "owner") and HOME_ANNOUNCE in scope_cap("u1", "admin")
    assert HOME_ANNOUNCE not in scope_cap("u1", "member", "ha")


def test_admin_implies_control():
    assert normalize_scopes({"home:admin"}) == {"home:admin", "home:read", "home:control"}
    assert normalize_scopes({"home:control"}) == {"home:control"}  # nada más lo implica


def test_caps_include_control():
    assert "home:control" in scope_cap(None, None, "tv")
    assert "home:control" in scope_cap("u", "member")
    assert "home:control" in scope_cap("u", "owner")
    assert "home:read" not in scope_cap("u", "member")


def test_tools_provide_has_no_implications():
    assert normalize_scopes({"tools:provide"}) == {"tools:provide"}
    assert "tools:provide" not in normalize_scopes({"home:admin"})


def test_household_scopes_match_cap():
    """Lo que ofrece `clients --scope` es exactamente el tope de un aparato del hogar `ha`."""
    from fogar_gateway.cli.clients import HOUSEHOLD_SCOPES
    from fogar_gateway.services.scopes import HA, household_cap

    assert len(HOUSEHOLD_SCOPES) == len(set(HOUSEHOLD_SCOPES))
    assert set(HOUSEHOLD_SCOPES) == household_cap(HA)


def test_tools_provide_in_every_cap():
    assert "tools:provide" in scope_cap(None, None)
    for role in ("owner", "admin", "member"):
        assert "tools:provide" in scope_cap("u", role)
