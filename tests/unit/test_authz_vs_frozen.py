"""El motor de antes de los roles propios (5.22), congelado aquí (copia literal): con los tres roles de
serie, el de ahora decide lo mismo, motivo y nivel incluidos, en todo el dominio. Y lo que añade: un
actor con su lista de acciones (`Actor.actions`)."""

from dataclasses import replace
from itertools import product
from typing import Final, get_args

import pytest

from fogar_gateway.services.authz import (
    ACTIONS,
    LEVELS,
    Action,
    Actor,
    ActorKind,
    Channel,
    Decision,
    DenyReason,
    Effect,
    Level,
    Resource,
    authorize,
    usable_levels,
)
from fogar_gateway.services.authz.registry import CREDENTIAL
from fogar_gateway.services.scopes import ADMIN_ROLES, ALL_SCOPES, HOME_ADMIN, MEMBER, OWNER, Role

_ROLES: Final = frozenset(get_args(Role))
_KINDS: Final = frozenset(get_args(ActorKind))
_CHANNELS: Final = frozenset(get_args(Channel))


# ── El motor viejo, congelado ───────────────────────────────────────────────────────────────
def _rank(level: str) -> int:
    return LEVELS.index(level)


def _old_authorize(actor: Actor, action: Action, resource: Resource | None = None) -> Decision:
    level: Level = action.level

    def decision(effect: Effect, reason: DenyReason | None = None) -> Decision:
        return Decision(effect, reason, level, action.id)

    if level not in LEVELS or actor.kind not in _KINDS or actor.channel not in _CHANNELS:
        return decision("deny", "policy_error")
    if actor.channel == "agent" and _rank(level) > _rank("operate"):
        return decision("deny", "agent_ceiling")
    system = actor.kind == "system"
    # La recuperación no depende del registro ni del recurso.
    if system and level == "manage":
        return decision("allow")

    ha = resource is not None and resource.type == "ha_entity"
    if resource is not None:
        # Cada tipo de recurso trae sus reglas; uno sin regla propia no hereda las de otro.
        if resource.type in ("person", "device"):
            if resource.owner is None:  # sin saber si es de un dueño, no se decide
                return decision("deny", "policy_error")
        elif resource.type == "conversation":
            if not system and not _sees_conversation(actor, resource):
                return decision("deny", "not_visible")
        elif resource.type != "ha_entity":
            return decision("deny", "policy_error")
        elif resource.override == "blocked":
            return decision("deny", "entity_blocked")
        elif resource.override not in (None, "all_delicate"):
            return decision("deny", "policy_error")
        elif (
            resource.override == "all_delicate" or resource.security_floor
        ) and _rank(level) < _rank("sensitive"):
            level = "sensitive"
            if actor.channel == "agent":
                return decision("deny", "agent_ceiling")

    # Desconocido = member; un rol que no es uno de los tres también.
    role: Role = OWNER if system else MEMBER
    if actor.kind == "person" and actor.role in _ROLES:
        role = actor.role
    privileged = system or (role in ADMIN_ROLES and HOME_ADMIN in actor.scopes)
    if ha and resource is not None and not privileged and resource.exposed is not True:
        return decision("deny", "not_exposed")
    if _rank(level) <= _rank("operate"):
        return decision("allow")
    if not privileged:
        return decision("deny", "insufficient_role" if role not in ADMIN_ROLES else "missing_scope")
    # Tocar a un dueño o su aparato (o dar ese rol): solo un dueño o la máquina.
    if resource is not None and resource.owner and not (system or role == OWNER):
        return decision("deny", "owner_required")
    if level == "manage" or action.read_only:
        return decision("allow")
    return decision("confirm")  # un acto sensible: el mismo llamante repite con `confirm: true`


def _sees_conversation(actor: Actor, resource: Resource) -> bool:
    """`visible_to`: las del hogar las ve toda persona o aparato de ese hogar; una privada, solo su
    dueño (ni un admin). Con los agentes limitados, además, la de un agente que no puede usar no
    existe para él, salvo que sea suya (la lee, no la continúa). Sin saber su agente, no se ve."""
    if (
        actor.home_id is None
        or resource.home_id != actor.home_id
        or resource.owner_user_id not in (None, actor.user_id)
    ):
        return False
    # Un aparato del hogar no tiene conversaciones suyas: `None == None` no cuenta.
    own = actor.user_id is not None and resource.owner_user_id == actor.user_id
    return own or actor.agents is None or resource.agent in actor.agents


# ── Con los roles de serie, idéntico ────────────────────────────────────────────────────────
_ACTS = (*ACTIONS.values(), Action("sin.registrar", "read"), Action("sin.registrar", "manage"),
         Action("nivel.raro", "raro"))  # type: ignore[arg-type]
_RESOURCES = (
    None,
    *(Resource("ha_entity", "x", exposed, override, security_floor=floor) for exposed, override, floor in product(
        (True, False, None), (None, "all_delicate", "blocked", "raro"), (False, True))),  # type: ignore[arg-type]
    *(Resource(kind, "x", owner=owner) for kind, owner in product(("person", "device"), (True, False, None))),
    *(Resource("conversation", "c", home_id=home, owner_user_id=user, agent=agent) for home, user, agent in product(
        ("home", "otra"), (None, "u1", "u2"), ("a", "b", None))),
    Resource("otro", "x"),  # type: ignore[arg-type]
)
_SCOPES = (frozenset(), frozenset({"home:read", "home:control"}), frozenset({HOME_ADMIN}))


def _someone_elses(actor: Actor, action: Action, resource: Resource | None) -> bool:
    if actor.kind == "system" or action.id not in CREDENTIAL or resource is None:
        return False
    if resource.type == "person":
        return True  # una contraseña, ni la propia: se cambia con la actual
    return resource.type == "device" and resource.person not in (None, actor.user_id)


@pytest.mark.parametrize("kind", ["system", "person", "unknown", "otro"])
@pytest.mark.parametrize("role", ["owner", "admin", "member", "raro"])
@pytest.mark.parametrize("user", ["u1", None])
def test_builtin_roles_decide_as_before(kind, role, user):
    for scopes, channel, agents in product(_SCOPES, (*get_args(Channel), "raro"), (None, frozenset({"a"}))):
        actor = Actor(kind, role, "home", user, "d", scopes, channel, "t", agents=agents)
        for action, resource in product(_ACTS, _RESOURCES):
            expected = _old_authorize(actor, action, resource)
            if expected.effect != "deny" and _someone_elses(actor, action, resource):
                # Lo único que cambia: la contraseña o la llave de otra persona, solo la máquina.
                expected = Decision("deny", "others_credential", expected.level, expected.action)
            assert authorize(actor, action, resource) == expected, (actor, action, resource)
        assert usable_levels(actor) == [
            level for level in LEVELS
            if _old_authorize(actor, Action(f"probe.{level}", level)).effect != "deny"
        ]


# ── Un actor con su lista de acciones ───────────────────────────────────────────────────────
def _with(*actions: str, scopes=ALL_SCOPES, channel="http") -> Actor:
    return Actor("person", MEMBER, "home", "u1", "d", scopes, channel, "t", actions=frozenset(actions))


def test_someone_in_between_does_only_what_is_listed():
    who = _with("conversations.read", "home.vocabulary.write")
    allowed = {a.id for a in ACTIONS.values() if authorize(who, a).effect != "deny"}
    assert allowed == {"conversations.read", "home.vocabulary.write"}
    # Menos que un miembro también se respeta: una acción de todos los días que no está, no.
    assert authorize(who, ACTIONS["ha.entity.act"]) == Decision(
        "deny", "insufficient_role", "operate", "ha.entity.act")


def test_a_list_never_opens_what_the_device_the_agent_or_the_owner_rule_close():
    everything = _with(*ACTIONS)
    delicate, update = ACTIONS["ha.entity.act.delicate"], ACTIONS["home.users.update"]
    assert authorize(everything, delicate).effect == "confirm"
    assert authorize(replace(everything, scopes=frozenset()), delicate).reason == "missing_scope"
    assert authorize(replace(everything, channel="agent"), delicate).reason == "agent_ceiling"
    assert authorize(everything, update, Resource("person", "u9", owner=True)).reason == "owner_required"
    private = Resource("conversation", "c", home_id="home", owner_user_id="u2")
    assert authorize(everything, ACTIONS["conversations.read"], private).reason == "not_visible"


def test_a_raised_entity_needs_the_delicate_permission():
    act = ACTIONS["ha.entity.act"]
    lock = Resource("ha_entity", "lock.x", True, security_floor=True)
    assert authorize(_with("ha.entity.act"), act, lock).reason == "insufficient_role"
    assert authorize(_with("ha.entity.act", "ha.entity.act.delicate"), act, lock).effect == "confirm"
    assert authorize(_with("ha.entity.act"), act, Resource("ha_entity", "light.x", False)).reason == "not_exposed"


def test_a_level_counts_only_when_the_whole_of_it_is_allowed():
    # `manage` en `levels` es «es administrador» para el panel y las apps: una acción no basta.
    reads = [a.id for a in ACTIONS.values() if a.level == "read"]
    assert usable_levels(_with(*reads, "home.vocabulary.write")) == ["read"]
    assert usable_levels(_with(*ACTIONS)) == list(LEVELS)
    assert usable_levels(_with()) == []
