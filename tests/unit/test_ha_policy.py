"""Política de control de Home Assistant (#464, I3): la tabla entera, quién es admin y que
falla cerrado."""

import inspect
import logging
from dataclasses import replace
from itertools import product

import pytest

from fogar_gateway.api.deps import Caller, Machine
from fogar_gateway.db.models import MembershipRecord, UserRecord
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.ha import policy
from fogar_gateway.services.ha.actions import CATALOG
from fogar_gateway.services.ha.policy import Decision, Everyday, actor_kind
from fogar_gateway.services.scopes import ALL_SCOPES
from fogar_gateway.services.stats import gateway_stats

WHO = {
    "machine": Actor("system", "owner", None, None, None, ALL_SCOPES, "http", ""),
    "admin": Actor("person", "admin", None, None, None, frozenset({"home:admin"}), "http", ""),
    "limited": Actor("unknown", "member", None, None, None, frozenset(), "http", ""),
    "otro": Actor("otro", "owner", None, None, None, ALL_SCOPES, "http", ""),  # type: ignore[arg-type]
}


def decide(actor, *args, **kwargs):
    return policy.decide(WHO[actor], *args, **kwargs)


def safe_decide(actor, *args, **kwargs):
    return policy.safe_decide(WHO[actor], *args, **kwargs)


ACTORS = ("machine", "admin", "limited")
LEVELS = ("everyday", "delicate")
EXPOSED = (True, False, None)
OVERRIDES = (None, "all_delicate", "blocked")


def _expected(actor, level, exposed, override) -> Decision:
    """El orden de la spec, escrito aparte de la implementación."""
    if override == "blocked":
        return Decision("deny", "entity_blocked")
    delicate = level == "delicate" or override == "all_delicate"
    if actor in ("machine", "admin"):
        return Decision("confirm") if delicate else Decision("allow")
    if exposed is not True:
        return Decision("deny", "not_exposed")
    if delicate:
        return Decision("deny", "delicate_requires_admin")
    return Decision("allow")


@pytest.mark.parametrize(
    ("actor", "level", "exposed", "override"), list(product(ACTORS, LEVELS, EXPOSED, OVERRIDES))
)
def test_decision_table(actor, level, exposed, override):
    assert decide(actor, level, exposed, override) == _expected(actor, level, exposed, override)


def test_decision_table_covers_every_combination():
    assert len(list(product(ACTORS, LEVELS, EXPOSED, OVERRIDES))) == 54


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # La tabla de la spec, fila a fila y a mano.
        (("machine", "everyday", None, None), Decision("allow")),
        (("machine", "delicate", False, None), Decision("confirm")),
        (("admin", "everyday", False, None), Decision("allow")),
        (("admin", "delicate", None, None), Decision("confirm")),
        (("limited", "everyday", True, None), Decision("allow")),
        (("limited", "everyday", False, None), Decision("deny", "not_exposed")),
        (("limited", "everyday", None, None), Decision("deny", "not_exposed")),
        (("limited", "delicate", True, None), Decision("deny", "delicate_requires_admin")),
        # La exposición va antes que el nivel.
        (("limited", "delicate", False, None), Decision("deny", "not_exposed")),
        # Encima de la tabla.
        (("machine", "everyday", True, "blocked"), Decision("deny", "entity_blocked")),
        (("admin", "everyday", True, "blocked"), Decision("deny", "entity_blocked")),
        (("limited", "everyday", True, "blocked"), Decision("deny", "entity_blocked")),
        (("admin", "everyday", True, "all_delicate"), Decision("confirm")),
        (("machine", "everyday", None, "all_delicate"), Decision("confirm")),
        (
            ("limited", "everyday", True, "all_delicate"),
            Decision("deny", "delicate_requires_admin"),
        ),
    ],
)
def test_decision_spec_rows(args, expected):
    assert decide(*args) == expected


def test_reason_only_on_deny():
    for combo in product(ACTORS, LEVELS, EXPOSED, OVERRIDES):
        decision = decide(*combo)
        assert (decision.reason is not None) == (decision.kind == "deny")


def test_decide_is_pure_sync():
    assert not inspect.iscoroutinefunction(decide)
    assert not inspect.iscoroutinefunction(safe_decide)


def _caller(scopes: set[str], *, role: str | None = None) -> Caller:
    device = Client(
        id="c1",
        key_hash="h",
        is_active=True,
        user_id="u1" if role else None,
        scopes=frozenset(scopes),
    )
    if role is None:
        return Caller(device=device)
    return Caller(
        device=device,
        user=UserRecord(id="u1", username="ana", display_name="Ana", password_hash="x"),
        membership=MembershipRecord(user_id="u1", home_id="home", role=role),
    )


def test_actor_kind():
    assert actor_kind(Machine()) == "machine"
    assert actor_kind(_caller({"home:admin", "home:read", "home:control"}, role="owner")) == "admin"
    # Manda el aparato, no la persona: el móvil de una dueña que solo pidió home:control.
    assert actor_kind(_caller({"home:control"}, role="owner")) == "limited"
    assert actor_kind(_caller({"home:control", "home:read"})) == "limited"
    assert actor_kind(_caller(set())) == "limited"


def test_safe_decide_matches_decide():
    for combo in product(ACTORS, LEVELS, EXPOSED, OVERRIDES):
        assert safe_decide(*combo) == decide(*combo)
    assert gateway_stats.snapshot()["home_assistant"]["policy_errors"] == 0


def test_safe_decide_fails_closed(monkeypatch, caplog):
    def boom(*_args, **_kwargs):
        raise RuntimeError("texto que no debe salir")

    monkeypatch.setattr(policy, "decide", boom)
    with caplog.at_level(logging.DEBUG, logger=policy.__name__):
        assert safe_decide("machine", "everyday", True, None) == Decision("deny", "policy_error")
    assert gateway_stats.snapshot()["home_assistant"]["policy_errors"] == 1
    assert "RuntimeError" in caplog.text
    assert "texto que no debe salir" not in caplog.text


def _physical_security_actions():
    """Abrir una cerradura, desarmar la alarma, abrir un garaje, una cancela o una puerta: lo que
    el catálogo ya marca `delicate` (ADR §2.4, suelo `sensitive` de seguridad física)."""
    from fogar_gateway.services.ha.actions import CATALOG, level_of

    def ent(entity_id, device_class=None):
        return {"entity_id": entity_id, "domain": entity_id.split(".")[0], "device_class": device_class}

    rows = [
        (CATALOG["lock"]["unlock"], ent("lock.puerta")),
        (CATALOG["lock"]["open"], ent("lock.puerta")),
        (CATALOG["alarm_control_panel"]["alarm_disarm"], ent("alarm_control_panel.casa")),
    ]
    for cls in ("garage", "gate", "door"):
        for action in ("open_cover", "set_cover_position"):
            rows.append((CATALOG["cover"][action], ent("cover.x", cls)))
    return [(spec, entity, level_of(spec, entity)) for spec, entity in rows]


def test_security_floor_is_a_rule_of_authorize_not_only_of_the_catalog():
    """ADR §2.4: aunque el catálogo dijera `everyday` (un error, un cambio), `authorize` no deja
    abrir una cerradura, desarmar la alarma ni abrir el garaje por debajo de `sensitive`."""
    from fogar_gateway.services.ha.policy import security_floor

    for spec, entity, _level in _physical_security_actions():
        assert security_floor(spec.domain, spec.action, entity["device_class"]), spec
        for override in (None, "all_delicate"):
            assert decide("limited", "everyday", True, override, security=True) == Decision(
                "deny", "delicate_requires_admin"
            )
            assert decide("admin", "everyday", True, override, security=True).kind == "confirm"
            assert decide("machine", "everyday", True, override, security=True).kind == "confirm"
    # Lo cotidiano de esas mismas entidades no lleva suelo: cerrar, armar, cerrar el garaje.
    for domain, action, cls in (
        ("lock", "lock", None), ("alarm_control_panel", "alarm_arm_away", None),
        ("cover", "close_cover", "garage"), ("cover", "open_cover", "shutter"),
        ("light", "turn_on", None),
    ):
        assert not security_floor(domain, action, cls), (domain, action, cls)


def test_locks_alarm_and_garage_have_a_sensitive_floor_that_no_override_lowers():
    rows = _physical_security_actions()
    assert len(rows) == 9
    for spec, _entity, level in rows:
        assert level == "delicate", (spec.domain, spec.action)
    for (spec, _entity, level), exposed, override in product(rows, EXPOSED, OVERRIDES):
        # Un override solo sube a delicado o bloquea; nunca baja de `delicate`.
        for actor in ACTORS:
            d = decide(actor, level, exposed, override)
            assert d.kind != "allow", (spec.domain, spec.action, actor, exposed, override)
            if actor == "limited":
                assert d.kind == "deny"  # un miembro o un aparato del hogar, nunca
            elif override != "blocked":
                assert d.kind == "confirm"  # admin/máquina: con confirmación expresa
            else:
                assert d == Decision("deny", "entity_blocked")


def test_the_only_overrides_are_all_delicate_and_blocked():
    # No existe un valor que baje un nivel: cualquier otro es un error que no abre nada.
    from typing import get_args

    from fogar_gateway.services.authz import Override

    assert set(get_args(Override)) == {"all_delicate", "blocked"}
    for weird in ("everyday", "allow", "none", ""):
        assert safe_decide("admin", "delicate", True, weird).kind != "allow"  # type: ignore[arg-type]
        assert safe_decide("limited", "delicate", True, weird).kind == "deny"  # type: ignore[arg-type]


def test_unknown_values_fail_closed():
    # Un valor fuera de los literales nunca acaba en allow.
    assert safe_decide("otro", "everyday", True, None).kind == "deny"  # type: ignore[arg-type]
    assert safe_decide("limited", "raro", True, None).kind == "deny"  # type: ignore[arg-type]
    assert safe_decide("admin", "raro", True, None).kind != "allow"  # type: ignore[arg-type]
    assert safe_decide("admin", "everyday", True, "raro").kind != "allow"  # type: ignore[arg-type]


def test_security_cover_tables_match_the_catalog():
    # El suelo tiene su propia tabla (a propósito: no se fía del catálogo), pero las dos deben
    # decir lo mismo: si una cambia sin la otra, el suelo y el catálogo divergen en silencio.
    from fogar_gateway.services.ha import actions

    assert policy._SECURITY_COVERS == actions._DANGEROUS_COVER_CLASSES
    assert policy._SECURITY_COVER_ACTIONS == actions._COVER_OPENS


def test_a_custom_role_reaches_the_policy_of_the_house():
    """La casa decide con la persona real, no con «admin o limitado»: su lista de acciones cuenta."""
    base = Actor("person", "member", "home", "u1", "phone", frozenset({"home:admin"}), "agent", "t")
    guard = replace(base, actions=frozenset({"ha.entity.act", "ha.entity.act.delicate"}))
    nobody = replace(base, actions=frozenset())
    assert policy.decide(guard, "delicate", False, None).kind == "confirm" and policy.kind_of(guard) == "admin"
    assert policy.decide(nobody, "everyday", True, None).kind == "deny" and policy.kind_of(nobody) == "limited"


def test_the_audited_reason_tells_a_missing_scope_from_a_missing_role():
    """Un dueño en un aparato sin `home:admin`: el cliente ve lo mismo; la auditoría, el motivo exacto."""
    owner = Actor("person", "owner", "home", "u1", "phone", frozenset({"home:control"}), "http", "t")
    for who, reason in ((owner, "missing_scope"), (replace(owner, role="member"), "insufficient_role")):
        decision = policy.decide(who, "delicate", True, None)
        assert decision.reason == "delicate_requires_admin"
        assert decision.fine is not None and decision.fine.reason == reason


# --- `decide_entity`: el ajuste «Cotidiana» y el interruptor de la propia integración ---


def _entity(entity_id: str, **extra) -> dict:
    return {
        "entity_id": entity_id, "domain": entity_id.split(".")[0], "device_class": None,
        "platform": "mqtt", "registry_id": "reg-1", "attributes": {"supported_features": 65535}, **extra,
    }


def _on(actor, entity, action, setting, exposed=True) -> Decision:
    return policy.decide_entity(
        WHO[actor], CATALOG[entity["domain"]][action], entity, exposed, setting
    )


MARKED = Everyday("reg-1")
UNKNOWN_ACTS = [
    ("switch.caldera", "turn_on"), ("switch.caldera", "turn_off"), ("switch.caldera", "toggle"),
    ("input_boolean.modo", "turn_on"), ("button.timbre", "press"), ("input_button.x", "press"),
    ("cover.sin_clase", "open_cover"), ("cover.sin_clase", "set_cover_position"),
]
# Un relé que HA enseña como otro dominio (`switch_as_x`) y una persiana `shutter` (puede ser un garaje).
RELAY = {"platform": "switch_as_x"}
SHUTTER = {"device_class": "shutter"}
UNKNOWN_BY_LOOKS = [
    ("light.porton", "turn_on", RELAY), ("light.porton", "toggle", RELAY), ("fan.x", "turn_on", RELAY),
    ("lock.x", "lock", RELAY), ("cover.x", "close_cover", RELAY),
    ("cover.garaje", "open_cover", SHUTTER), ("cover.garaje", "set_cover_position", SHUTTER),
]


@pytest.mark.parametrize(
    ("entity_id", "action", "extra"),
    [*((e, a, {}) for e, a in UNKNOWN_ACTS), *UNKNOWN_BY_LOOKS],
)
def test_the_unknown_asks_until_marked_everyday(entity_id, action, extra):
    ent = _entity(entity_id, **extra)
    for actor in ("machine", "admin"):
        assert _on(actor, ent, action, None) == Decision("confirm")
        assert _on(actor, ent, action, MARKED) == Decision("allow")
    assert _on("limited", ent, action, None) == Decision("deny", "delicate_requires_admin")
    assert _on("limited", ent, action, MARKED) == Decision("allow")
    assert _on("limited", ent, action, MARKED, exposed=None) == Decision("deny", "not_exposed")
    assert _on("admin", ent, action, "blocked") == Decision("deny", "entity_blocked")
    assert _on("admin", ent, action, "all_delicate") == Decision("confirm")


@pytest.mark.parametrize("registry_id", ["reg-2", None, "", 3])
def test_everyday_dies_with_the_entity_it_was_given_to(registry_id):
    ent = _entity("switch.caldera", registry_id=registry_id)
    assert _on("admin", ent, "turn_on", MARKED) == Decision("confirm")
    assert _on("admin", ent, "turn_on", Everyday(None)) == Decision("confirm")


@pytest.mark.parametrize(
    ("ent", "action"),
    [
        (_entity("lock.x"), "unlock"), (_entity("lock.x"), "open"),
        (_entity("alarm_control_panel.x"), "alarm_disarm"),
        (_entity("valve.x"), "open_valve"), (_entity("valve.x"), "set_valve_position"),
        (_entity("siren.x"), "turn_on"), (_entity("scene.x"), "turn_on"), (_entity("script.x"), "turn_on"),
        *((_entity("cover.x", device_class=c), a) for c in ("garage", "gate", "door")
          for a in ("open_cover", "set_cover_position")),
    ],
)
def test_everyday_never_lowers_what_is_dangerous(ent, action):
    """Aunque la fila se escriba a mano en la BD, o la persiana sin clase resulte ser un garaje."""
    assert _on("admin", ent, action, MARKED) == Decision("confirm")
    assert _on("limited", ent, action, MARKED) == Decision("deny", "delicate_requires_admin")


def test_what_was_everyday_stays_everyday():
    for entity_id, action in (("light.x", "turn_on"), ("climate.x", "set_temperature"), ("fan.x", "turn_on"),
                              ("media_player.x", "media_play"), ("vacuum.x", "start"), ("lock.x", "lock"),
                              ("cover.x", "close_cover"), ("cover.x", "stop_cover")):
        for setting in (None, MARKED):
            assert _on("limited", _entity(entity_id), action, setting) == Decision("allow")
    assert _on("limited", _entity("cover.x", device_class="blind"), "open_cover", None) == Decision("allow")
    # Una persiana `shutter` se sigue cerrando y parando sin pedir nada.
    for action in ("close_cover", "stop_cover"):
        assert _on("limited", _entity("cover.x", **SHUTTER), action, None) == Decision("allow")


def test_the_integration_own_switch_is_always_blocked():
    """El que corta el acceso de Fogar a la casa: por su integración, se llame como se llame."""
    own = _entity("switch.renombrado", platform="fogar")
    for actor, setting in product(ACTORS, (None, MARKED, "all_delicate", "blocked")):
        for action in ("turn_on", "turn_off", "toggle"):
            assert _on(actor, own, action, setting) == Decision("deny", "entity_blocked")
    assert _on("admin", _entity("light.x", platform="fogar"), "turn_on", None) == Decision("allow")


def test_decide_entity_fails_closed(caplog):
    for setting in ("raro", 3):
        assert _on("admin", _entity("light.x"), "turn_on", setting) == Decision("deny", "policy_error")
    broken = policy.decide_entity(WHO["admin"], CATALOG["light"]["turn_on"], None, True, None)  # type: ignore[arg-type]
    assert broken == Decision("deny", "policy_error")
