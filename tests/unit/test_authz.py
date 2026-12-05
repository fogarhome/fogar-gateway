"""`authorize` (ADR 2026-12-04): la matriz a mano, y las propiedades por enumeración exhaustiva
del dominio (es finito: no hace falta generar nada)."""

import inspect
import logging
from dataclasses import replace
from itertools import product
from typing import get_args

import pytest

from fogar_gateway.services import authz
from fogar_gateway.services.authz import (
    ACTIONS,
    LEVELS,
    Action,
    Actor,
    Channel,
    Decision,
    Resource,
    authorize,
    safe_authorize,
    usable_levels,
)
from fogar_gateway.services.authz import engine as authorize_module
from fogar_gateway.services.scopes import ALL_SCOPES

KINDS = ("system", "person", "unknown")
ROLES = ("owner", "admin", "member")
SCOPES = (frozenset(), frozenset({"home:read", "home:control"}), frozenset({"home:admin"}), ALL_SCOPES)
CHANNELS = get_args(Channel)
ACTS = tuple(
    Action(f"t.{level}.{'r' if read_only else 'a'}", level, read_only)
    for level, read_only in product(LEVELS, (False, True))
)
RESOURCES = (None, *(
    Resource("ha_entity", "light.x", exposed, override)
    for exposed, override in product((True, False, None), (None, "all_delicate", "blocked"))
), *(
    Resource(kind, "x", owner=owner) for kind, owner in product(("person", "device"), (True, False, None))
), *(
    Resource("conversation", "c", home_id=home, owner_user_id=user)
    for home, user in product(("home", "otra"), (None, "u1", "u2"))
))


def _actor(kind="person", role="member", scopes=frozenset(), channel="http") -> Actor:
    return Actor(kind, role, "home", None, "dev", scopes, channel, "trace")  # type: ignore[arg-type]


def _all():
    for kind, role, scopes, channel, action, resource in product(
        KINDS, ROLES, SCOPES, CHANNELS, ACTS, RESOURCES
    ):
        yield _actor(kind, role, scopes, channel), action, resource


def test_domain_is_big_enough_to_mean_something():
    assert sum(1 for _ in _all()) == 3 * 3 * 4 * 7 * 8 * 22


@pytest.mark.parametrize(
    ("actor", "action", "expected"),
    [
        # read/operate: todos
        (_actor("unknown"), "ha.entity.act", Decision("allow", None, "operate", "ha.entity.act")),
        (_actor("person", "member"), "ha.entity.act", Decision("allow", None, "operate", "ha.entity.act")),
        # sensitive (acto): admin/owner con home:admin confirman; el resto, no
        (_actor("person", "admin", frozenset({"home:admin"})), "ha.entity.act.delicate",
         Decision("confirm", None, "sensitive", "ha.entity.act.delicate")),
        (_actor("person", "owner", frozenset({"home:admin"})), "ha.entity.act.delicate",
         Decision("confirm", None, "sensitive", "ha.entity.act.delicate")),
        (_actor("system", "owner", ALL_SCOPES), "ha.entity.act.delicate",
         Decision("confirm", None, "sensitive", "ha.entity.act.delicate")),
        (_actor("person", "member", frozenset({"home:admin"})), "ha.entity.act.delicate",
         Decision("deny", "insufficient_role", "sensitive", "ha.entity.act.delicate")),
        (_actor("unknown", "member", frozenset({"home:read"})), "ha.entity.act.delicate",
         Decision("deny", "insufficient_role", "sensitive", "ha.entity.act.delicate")),
        # admin sin home:admin en el aparato: el scope manda
        (_actor("person", "owner", frozenset({"home:control"})), "ha.entity.act.delicate",
         Decision("deny", "missing_scope", "sensitive", "ha.entity.act.delicate")),
        # sensitive (lectura): allow, sin confirmar
        (_actor("person", "admin", frozenset({"home:admin"})), "home.users.list",
         Decision("allow", None, "sensitive", "home.users.list")),
        (_actor("unknown", "member", frozenset({"home:read"})), "home.users.list",
         Decision("deny", "insufficient_role", "sensitive", "home.users.list")),
        # manage
        (_actor("person", "admin", frozenset({"home:admin"})), "system.admin_token.use",
         Decision("allow", None, "manage", "system.admin_token.use")),
        (_actor("person", "member", frozenset({"home:admin"})), "system.admin_token.use",
         Decision("deny", "insufficient_role", "manage", "system.admin_token.use")),
        (_actor("system", "owner", ALL_SCOPES), "system.admin_token.use",
         Decision("allow", None, "manage", "system.admin_token.use")),
    ],
)
def test_matrix_rows(actor, action, expected):
    assert authorize(actor, ACTIONS[action]) == expected


def test_ceiling_of_the_agent_is_operate():
    boss = _actor("person", "owner", ALL_SCOPES, "agent")
    assert authorize(boss, ACTIONS["ha.entity.act"]).effect == "allow"
    for name in ("ha.entity.act.delicate", "home.users.list", "system.admin_token.use"):
        assert authorize(boss, ACTIONS[name]) == Decision(
            "deny", "agent_ceiling", ACTIONS[name].level, name
        )
    # El ajuste que vuelve todo delicado también sube por encima del techo.
    raised = authorize(boss, ACTIONS["ha.entity.act"], Resource("ha_entity", "light.x", True, "all_delicate"))
    assert (raised.effect, raised.reason, raised.level) == ("deny", "agent_ceiling", "sensitive")


def test_system_manage_does_not_depend_on_registry_or_resource(monkeypatch):
    manage = Action("system.cualquiera", "manage")  # ni siquiera está registrada
    monkeypatch.setattr(authz.registry, "ACTIONS", {}, raising=False)
    assert authorize(_actor("system", "owner", ALL_SCOPES), manage).effect == "allow"
    bad = Resource("ha_entity", "x", None, "raro")  # type: ignore[arg-type]
    assert authorize(_actor("system", "owner", ALL_SCOPES), manage, bad).effect == "allow"


def test_resource_rules_of_a_ha_entity():
    op, delicate = ACTIONS["ha.entity.act"], ACTIONS["ha.entity.act.delicate"]
    limited = _actor("unknown", "member", frozenset({"home:read", "home:control"}))
    admin = _actor("person", "owner", frozenset({"home:admin"}))

    def res(exposed, override=None):
        return Resource("ha_entity", "light.x", exposed, override)

    assert authorize(limited, op, res(True)).effect == "allow"
    assert authorize(limited, op, res(False)).reason == "not_exposed"
    assert authorize(limited, op, res(None)).reason == "not_exposed"
    assert authorize(limited, delicate, res(False)).reason == "not_exposed"  # la exposición va antes
    assert authorize(limited, delicate, res(True)).reason == "insufficient_role"
    assert authorize(limited, op, res(True, "all_delicate")).reason == "insufficient_role"
    assert authorize(admin, op, res(False)).effect == "allow"  # el admin no necesita exposición
    assert authorize(admin, op, res(True, "all_delicate")).effect == "confirm"
    for who in (limited, admin):
        assert authorize(who, op, res(True, "blocked")).reason == "entity_blocked"


def test_security_floor_of_a_ha_entity_is_never_below_sensitive():
    # ADR §2.4: cerraduras, alarma y garaje. Aunque la acción llegue como `operate`, es `sensitive`.
    op = ACTIONS["ha.entity.act"]
    floor = Resource("ha_entity", "lock.x", True, None, security_floor=True)
    limited = _actor("unknown", "member", frozenset({"home:read", "home:control"}))
    member = _actor("person", "member", frozenset({"home:control"}))
    admin = _actor("person", "owner", frozenset({"home:admin"}))
    assert authorize(limited, op, floor) == Decision("deny", "insufficient_role", "sensitive", op.id)
    assert authorize(member, op, floor).effect == "deny"
    assert authorize(admin, op, floor) == Decision("confirm", None, "sensitive", op.id)
    assert authorize(_actor("system", "owner", ALL_SCOPES), op, floor).effect == "confirm"
    agent = _actor("person", "owner", frozenset({"home:admin"}), channel="agent")
    assert authorize(agent, op, floor).reason == "agent_ceiling"
    blocked = Resource("ha_entity", "lock.x", True, "blocked", security_floor=True)
    assert authorize(admin, op, blocked).reason == "entity_blocked"


def test_ha_rules_only_apply_to_ha_entities():
    # Un recurso de otro tipo no hereda `exposed`/`override` (con ellos un admin vería `blocked`, un
    # miembro `not_exposed`): sin regla propia es deny `policy_error` para todos.
    other = Resource("otro", "x", True, None)  # type: ignore[arg-type]
    op = ACTIONS["ha.entity.act"]
    for who in (
        _actor("unknown", "member", frozenset({"home:control"})),
        _actor("person", "owner", frozenset({"home:admin"})),
    ):
        assert authorize(who, op, other) == Decision("deny", "policy_error", "operate", op.id)


def test_owner_rule_of_a_person_or_device():
    # Tocar a un dueño, su aparato o dar ese rol: solo un dueño o la máquina (hoy `_require_owner_level`).
    manage = Action("t.manage", "manage")
    boss = _actor("person", "owner", frozenset({"home:admin"}))
    admin = _actor("person", "admin", frozenset({"home:admin"}))
    for kind in ("person", "device"):
        of_owner, plain = Resource(kind, "x", owner=True), Resource(kind, "x", owner=False)
        assert authorize(boss, manage, of_owner).effect == "allow"
        assert authorize(_actor("system", "owner", ALL_SCOPES), manage, of_owner).effect == "allow"
        assert authorize(admin, manage, plain).effect == "allow"
        assert authorize(admin, manage, of_owner) == Decision("deny", "owner_required", "manage", manage.id)
        # Antes va el rol y el scope: un miembro, o un admin sin `home:admin`, no llegan a la regla.
        assert authorize(_actor("person", "member", frozenset({"home:admin"})), manage, of_owner).reason == (
            "insufficient_role"
        )
        assert authorize(_actor("unknown"), manage, of_owner).reason == "insufficient_role"
        assert authorize(_actor("person", "admin"), manage, of_owner).reason == "missing_scope"
        # Sin saber si es de un dueño, no se decide.
        unsure = Resource(kind, "x", owner=None)
        assert authorize(boss, manage, unsure) == Decision("deny", "policy_error", "manage", manage.id)


def test_visibility_rule_of_a_conversation():
    # `visible_to`: las del hogar, toda persona o aparato del hogar; una privada, solo su dueño
    # (ni un admin); otro hogar, nadie; la máquina las ve todas.
    read = ACTIONS["conversations.read"]

    def conv(owner, home="home"):
        return Resource("conversation", "c", home_id=home, owner_user_id=owner)

    me = Actor("person", "member", "home", "u1", "d", frozenset(), "http", "t")
    boss = Actor("person", "owner", "home", "u9", "d", ALL_SCOPES, "http", "t")
    tv = Actor("unknown", "member", "home", None, "tv", frozenset(), "http", "t")
    system = Actor("system", "owner", None, None, None, ALL_SCOPES, "http", "t")
    assert authorize(me, read, conv(None)).effect == authorize(me, read, conv("u1")).effect == "allow"
    assert authorize(me, read, conv("u2")).reason == "not_visible"
    assert authorize(boss, read, conv("u1")).reason == "not_visible"  # ni un owner ve la privada ajena
    assert authorize(tv, read, conv(None)).effect == "allow"
    assert authorize(tv, read, conv("u1")).reason == "not_visible"
    assert authorize(me, read, conv(None, home="otra")).reason == "not_visible"
    assert authorize(system, read, conv("u1")).effect == "allow"
    # Un actor sin hogar o un recurso sin hogar: nada.
    assert authorize(replace(me, home_id=None), read, conv(None, home=None)).reason == "not_visible"


def test_usable_levels_are_what_the_panel_may_show():
    boss = _actor("person", "owner", ALL_SCOPES)
    assert usable_levels(boss) == ["read", "operate", "sensitive", "manage"]
    assert usable_levels(_actor("system", "owner", ALL_SCOPES)) == list(LEVELS)
    # Admin sin `home:admin` en este aparato, un miembro y el desconocido: sin sensitive ni manage.
    for who in (
        _actor("person", "admin", frozenset({"home:read"})),
        _actor("person", "member", ALL_SCOPES),
        _actor("unknown", "owner", ALL_SCOPES),
    ):
        assert usable_levels(who) == ["read", "operate"]


def test_is_pure_sync():
    assert not inspect.iscoroutinefunction(authorize)
    assert not inspect.iscoroutinefunction(safe_authorize)


# ── Propiedades, por enumeración de todo el dominio ─────────────────────────────────────────


def test_property_member_and_unknown_never_get_sensitive_or_manage():
    for actor, action, resource in _all():
        if actor.kind == "system" or (actor.role != "member" and actor.kind == "person"):
            continue
        d = authorize(actor, action, resource)
        if d.level in ("sensitive", "manage"):
            assert d.effect == "deny", (actor, action, resource, d)


def test_property_unknown_is_a_member_whatever_its_role_says():
    for actor, action, resource in _all():
        if actor.kind != "unknown":
            continue
        as_member = _actor("person", "member", actor.scopes, actor.channel)
        assert authorize(actor, action, resource) == authorize(as_member, action, resource)


def test_property_agent_never_goes_past_operate():
    for actor, action, resource in _all():
        if actor.channel != "agent":
            continue
        d = authorize(actor, action, resource)
        assert d.effect == "deny" or LEVELS.index(d.level) <= LEVELS.index("operate"), (actor, action, d)


def test_property_without_home_admin_never_sensitive_or_manage_except_system():
    for actor, action, resource in _all():
        if actor.kind == "system" or "home:admin" in actor.scopes:
            continue
        d = authorize(actor, action, resource)
        if d.level in ("sensitive", "manage"):
            assert d.effect == "deny", (actor, action, resource, d)


def test_property_deny_has_reason_and_only_deny_has_one():
    for actor, action, resource in _all():
        d = authorize(actor, action, resource)
        assert (d.reason is not None) == (d.effect == "deny")
        assert d.action == action.id


def test_property_confirm_only_for_sensitive_acts():
    for actor, action, resource in _all():
        d = authorize(actor, action, resource)
        if d.effect == "confirm":
            assert d.level == "sensitive" and not action.read_only


def test_property_a_sensitive_read_is_never_a_confirm():
    for actor, action, resource in _all():
        if action.read_only and action.level == "sensitive":
            assert authorize(actor, action, resource).effect != "confirm"


@pytest.mark.parametrize("bad", ["raro", "", "Read", None])
def test_property_unknown_level_denies(bad):
    action = Action("t.raro", bad)  # type: ignore[arg-type]
    for actor, _, resource in _all():
        d = authorize(actor, action, resource)
        assert d.effect == "deny" and d.reason == "policy_error"


def test_property_unknown_actor_kind_or_channel_denies():
    for kind, channel in (("otro", "http"), ("person", "otro")):
        for action in ACTS:
            d = authorize(_actor(kind, "owner", ALL_SCOPES, channel), action)
            assert (d.effect, d.reason) == ("deny", "policy_error")


def test_property_an_unknown_role_is_a_member():
    for action in ACTS:
        odd = _actor("person", "superadmin", ALL_SCOPES)
        member = _actor("person", "member", ALL_SCOPES)
        assert authorize(odd, action) == authorize(member, action)


def test_property_any_exception_denies(monkeypatch, caplog):
    def boom(*_a):
        raise RuntimeError("texto que no debe salir")

    monkeypatch.setattr(authorize_module, "authorize", boom)
    before = authorize_module.policy_errors["RuntimeError"]
    with caplog.at_level(logging.DEBUG, logger=authorize_module.__name__):
        for actor, action, resource in list(_all())[:200]:
            d = safe_authorize(actor, action, resource)
            assert (d.effect, d.reason, d.action) == ("deny", "policy_error", action.id)
    assert authorize_module.policy_errors["RuntimeError"] == before + 200
    assert "RuntimeError" in caplog.text and "texto que no debe salir" not in caplog.text


def test_safe_authorize_matches_authorize_when_nothing_fails():
    for actor, action, resource in _all():
        assert safe_authorize(actor, action, resource) == authorize(actor, action, resource)


def test_registry_ids_are_stable_and_well_formed():
    import re

    for key, action in ACTIONS.items():
        assert key == action.id and re.fullmatch(r"[a-z_]+(\.[a-z_]+)+", key)
        assert action.level in LEVELS
    with pytest.raises(TypeError):
        ACTIONS["x"] = Action("x", "read")  # type: ignore[index]
