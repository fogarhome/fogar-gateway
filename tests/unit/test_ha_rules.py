"""Las reglas de la casa (`services/ha/rules.py`) y cómo entran en la decisión: solo recortan."""

from dataclasses import replace

import pytest

from fogar_gateway.services.authz import ACTIONS, Actor, Resource, authorize, speaks_for_home
from fogar_gateway.services.authz.permissions import held, usable
from fogar_gateway.services.ha import actions as catalog
from fogar_gateway.services.ha.policy import Everyday, decide_entity
from fogar_gateway.services.ha.rules import DENY_ALL, HouseRules, Rule, forbidden, house_rules
from tests.unit.test_ha_agent_tools import (
    ADMIN,
    APPROVER,
    HOUSEHOLD,
    MEMBER,
    FakeHome,
    _Env,
    act,
    check,
    ent,
    search,
    seen,  # noqa: F401 — fixture
)

ALL = Rule("all")


def allow(rule: Rule) -> Rule:
    return replace(rule, allow=True)


def of(*own: Rule, role: tuple[Rule, ...] = ()) -> HouseRules:
    return HouseRules(tuple(own), role)


def light(**over) -> dict:
    base = ent("light.salon", registry_id="reg-1") | {"device_id": "dev-1"}
    return base | over


def can(rules: HouseRules | None, entity: dict | None = None, action: str = "turn_on") -> bool:
    entity = entity or light()
    return not forbidden(rules, catalog.CATALOG[entity["domain"]][action], entity)


ENTITY = Rule("entity", entity_id="light.salon", registry_id="reg-1")
DEVICE = Rule("device", device_id="dev-1")
ROOM_KIND = Rule("area_domain", area_id="salon", domain="light")
ROOM = Rule("area", area_id="salon")
KIND = Rule("domain", domain="light")
BY_RANK = [ENTITY, DEVICE, ROOM_KIND, ROOM, ALL]


def test_no_rules_forbid_nothing():
    assert can(None) and can(HouseRules())


@pytest.mark.parametrize("rule", [*BY_RANK, KIND])
def test_each_target_forbids_what_it_names_and_nothing_else(rule):
    other = ent("climate.cocina", area="cocina", registry_id="reg-9") | {"device_id": "dev-9"}
    assert not can(of(rule))
    assert can(of(rule), other, "turn_off") is (rule is not ALL)


@pytest.mark.parametrize("i", range(len(BY_RANK) - 1))
def test_the_most_specific_wins_both_ways(i):
    fine, broad = BY_RANK[i], BY_RANK[i + 1]
    assert can(of(allow(fine), broad)) and not can(of(fine, allow(broad)))


def test_room_and_kind_weigh_the_same_and_a_tie_forbids():
    assert not can(of(allow(ROOM), KIND)) and not can(of(ROOM, allow(KIND)))


def test_a_rule_of_the_person_beats_a_finer_one_of_the_role():
    assert can(of(allow(ALL), role=(ENTITY,)))
    assert not can(of(ALL, role=(allow(ENTITY),)))
    assert not can(of(allow(Rule("area", area_id="cocina")), role=(ENTITY,)))  # no encaja: manda el rol


def test_renaming_never_frees_and_taking_the_name_never_opens():
    renamed, impostor = light(entity_id="light.otra"), light(registry_id="reg-2")
    assert not can(of(ENTITY), renamed) and not can(of(ENTITY), impostor)
    assert can(of(allow(ENTITY), ALL), renamed) and not can(of(allow(ENTITY), ALL), impostor)
    yaml = Rule("entity", entity_id="light.salon")  # HA no le da id interno
    assert can(of(allow(yaml), ALL), light(registry_id=None)) and not can(of(allow(yaml), ALL))


def test_an_entity_without_room_or_device_is_in_none():
    bare = light(area_id=None, device_id=None)
    assert can(of(ROOM, DEVICE, ROOM_KIND), bare)
    # Una regla mal guardada, sin su habitación, no se entiende: prohíbe.
    assert not can(of(Rule("area")), bare)


@pytest.mark.parametrize("bad", [
    Rule("raro"), Rule("entity"), Rule("device"), Rule("area_domain", area_id="salon"),
    Rule("all", allow=True, area_id="salon"),
])
def test_what_cannot_be_read_forbids_everything(bad):
    assert not can(of(allow(bad), allow(ENTITY)), light())


AGGREGATES = [
    (ent("scene.cine"), "turn_on"), (ent("script.noche"), "turn_on"),
    (ent("light.grupo", platform="group"), "turn_on"), (ent("switch.enchufe"), "turn_on"),
    (ent("button.puerta"), "press"), (ent("cover.rara", attributes={"supported_features": 3}), "open_cover"),
]


@pytest.mark.parametrize(("entity", "action"), AGGREGATES, ids=lambda x: x["entity_id"] if isinstance(x, dict) else x)
def test_what_may_move_other_things_needs_its_own_permission(entity, action):
    far = Rule("entity", entity_id="lock.trastero")
    exact = Rule("entity", entity_id=entity["entity_id"], allow=True)
    kind = Rule("domain", domain=entity["domain"], allow=True)
    assert can(None, entity, action) and can(of(allow(ENTITY)), entity, action)  # sin prohibiciones, igual
    assert not can(of(far), entity, action) and not can(of(role=(far,)), entity, action)
    assert not can(of(far, kind), entity, action)  # el permiso de su tipo no basta
    assert can(of(far, exact), entity, action) and can(of(far, kind, role=(exact,)), entity, action)
    assert not can(of(ALL, role=(exact,)), entity, action)  # la persona manda
    assert can(of(allow(ALL), role=(far,)), entity, action)  # ninguna prohibición le aplica


def test_a_normal_light_is_not_touched_by_a_rule_of_another():
    assert can(of(Rule("entity", entity_id="lock.trastero")))


# --- quién puede hablar por el hogar ----------------------------------------------------------


@pytest.mark.parametrize(("own", "role", "member", "speaks"), [
    ((), (), (), True), ((), (), (KIND,), True), ((), (KIND,), (KIND,), True),
    ((), (KIND,), (), False), ((KIND,), (), (), False), ((allow(KIND),), (), (), True),
    ((), (KIND,), (KIND, allow(ENTITY)), False),  # al miembro le abren una luz que a él no
    ((), (KIND, allow(ENTITY)), (KIND, allow(ENTITY)), True), ((allow(ALL),), (KIND,), (), True),
])
def test_more_prohibitions_than_a_member_do_not_speak_for_the_home(own, role, member, speaks):
    rules = house_rules(own, role, member)
    assert (rules is None or rules.speaks) is speaks
    assert speaks_for_home(replace(MEMBER, rules=rules)) is speaks
    home = Resource("conversation", "c", home_id="home", agent="main")
    who = replace(MEMBER, channel="http", rules=rules)
    assert (authorize(who, ACTIONS["conversations.write"], home).effect == "allow") is speaks
    assert authorize(who, ACTIONS["conversations.read"], home).effect == "allow"


# --- en la decisión ---------------------------------------------------------------------------


def decide(who, entity, action, setting=None):
    return decide_entity(who, catalog.CATALOG[entity["domain"]][action], entity, entity["exposed"], setting)


LOCK = ent("lock.entrada", area="entrada")


def test_a_rule_is_its_own_reason_and_beats_the_setting():
    who = replace(ADMIN, rules=of(ALL))
    d = decide(who, LOCK, "unlock")
    assert (d.kind, d.reason) == ("deny", "house_rule") and d.fine is not None and d.fine.reason == "house_rule"
    switch = ent("switch.tele", registry_id="r")
    assert decide(who, switch, "turn_on", Everyday("r")).reason == "house_rule"
    assert decide(who, LOCK, "unlock", "blocked").reason == "entity_blocked"


def test_allow_never_gives_what_the_role_does_not():
    every = of(allow(ALL), allow(Rule("entity", entity_id="lock.entrada")))
    assert decide(replace(MEMBER, rules=every), LOCK, "unlock").reason == "delicate_requires_admin"
    assert decide(replace(MEMBER, rules=every), light(exposed=False), "turn_on").reason == "not_exposed"
    assert decide(replace(ADMIN, rules=every), LOCK, "unlock", "blocked").reason == "entity_blocked"


def test_the_machine_has_no_rules():
    machine = Actor("system", "owner", None, None, None, frozenset(), "http", "t", rules=DENY_ALL)
    assert decide(machine, light(), "turn_on").kind == "allow"


def test_unknown_rules_forbid_everything():
    assert decide(replace(MEMBER, rules=DENY_ALL), light(), "turn_on").reason == "house_rule"
    assert not speaks_for_home(replace(MEMBER, rules=DENY_ALL))


def test_who_is_restricted_gives_nothing_over_the_house_but_keeps_using_it():
    web = replace(ADMIN, channel="http", scopes=ADMIN.scopes | {"home:read"})
    limited = replace(web, rules=of(KIND))
    assert held(web) - held(limited) == {"house.control", "house.open"}
    assert usable(limited) == usable(web)
    assert held(replace(web, rules=of(allow(KIND)))) == held(web)


# --- por el agente ----------------------------------------------------------------------------


@pytest.mark.parametrize("who", [ADMIN, MEMBER, HOUSEHOLD], ids=["admin", "member", "household"])
async def test_the_agent_refuses_and_never_asks(seen, who):  # noqa: F811
    home = FakeHome(LOCK, light())
    who = replace(who, rules=of(role=(Rule("domain", domain="lock"),)))
    result = await check(home, "lock.entrada", "unlock", who)
    assert (result.decision, result.reason) == ("deny", "house_rule")
    assert (await check(home, "light.salon", "turn_on", who)).decision == "allow"
    found = await search(home, who, query="entrada", detail=True)
    assert {a["decision"] for a in found["results"][0]["actions"]} == {"deny"}  # se ve, no se toca


async def test_an_approval_counts_the_rules_of_who_speaks_and_of_who_approves(seen):  # noqa: F811
    from fogar_gateway.services.tools.calls import ToolFailure

    home = FakeHome(LOCK)
    no_locks = of(Rule("domain", domain="lock"))
    for who, approver in ((replace(MEMBER, rules=no_locks), APPROVER),
                          (MEMBER, replace(APPROVER, rules=no_locks))):
        with pytest.raises(ToolFailure) as e:
            await act(home, "lock.entrada", "unlock", who, approver)
        assert e.value.code == "house_rule" and home.calls == []
    await act(home, "lock.entrada", "unlock", MEMBER, APPROVER)
    assert len(home.calls) == 1


async def test_a_rule_put_between_the_approval_and_the_act_counts(seen, monkeypatch):  # noqa: F811
    """Por el camino entero del plugin, con las reglas leídas en cada llamada."""
    from fogar_gateway.services.tools import store as tools_store

    home = FakeHome(LOCK)
    env = _Env(monkeypatch, home)
    unlock = {"entity_id": "lock.entrada", "action": "unlock"}
    assert (await env.calls.check(env.plugin_call(unlock, "tc-1"))).decision == "approval"
    monkeypatch.setattr(tools_store, "speaker_rules", lambda *a: of(Rule("domain", domain="lock")))
    env.grants["tc-1"] = APPROVER
    result = await env.calls.handle(env.plugin_call(unlock, "tc-1"))
    assert not result.ok and home.calls == []

    def boom(*a):
        raise RuntimeError

    monkeypatch.setattr(tools_store, "speaker_rules", boom)
    assert (await env.calls.check(env.plugin_call(unlock, "tc-2"))).decision == "deny"
