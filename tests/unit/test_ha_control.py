"""`services/ha/control.py`: every `Result` outcome, without HTTP and without a database."""

import pytest

from fogar_gateway.services.audit import AuditUnavailable
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.ha import control, store
from fogar_gateway.services.ha.client import HaError

WHO = Actor("system", "owner", None, None, None, frozenset(), "http", "")


def _req(kind="machine", actor="machine", client_id=None, user_id=None) -> control.Requester:
    return control.Requester(WHO, kind, "home", actor, client_id, user_id)


@pytest.mark.parametrize(
    ("who", "expected"),
    [
        (WHO, ("machine", "machine", None, None)),
        (
            Actor("person", "admin", "home", "u1", "mac", frozenset({"home:admin"}), "agent", "t"),
            ("admin", "device", "mac", "u1"),
        ),
        # An admin's device without `home:admin` is limited, as over HTTP.
        (
            Actor("person", "admin", "home", "u1", "mac", frozenset({"home:control"}), "http", "t"),
            ("limited", "device", "mac", "u1"),
        ),
        (
            Actor("person", "member", "home", "u2", "phone", frozenset({"home:admin"}), "http", "t"),
            ("limited", "device", "phone", "u2"),
        ),
        # The household conversation, or the agent with no device behind its turn: never the machine.
        (
            Actor("unknown", "member", "home", None, None, frozenset(), "agent", "t"),
            ("limited", "device", None, None),
        ),
    ],
)
def test_requester_for_actor_derives_kind_and_record_from_the_audited_identity(who, expected):
    req = control.Requester.for_actor(who, "home")
    assert (req.kind, req.actor, req.client_id, req.user_id) == expected
    assert req.who is who and req.home_id == "home"


def _light(**extra) -> dict:
    return {
        "entity_id": "light.salon", "domain": "light", "device_class": None, "exposed": True,
        "attributes": {"supported_color_modes": ["brightness"]}, **extra,
    }


def _lock() -> dict:
    return {
        "entity_id": "lock.entrada", "domain": "lock", "device_class": None, "exposed": True,
        "attributes": {},
    }


class _Home:
    def __init__(self, *entities: dict, status: str = "ready", fail: HaError | None = None):
        self.status = status
        self.fail = fail
        self.calls: list[tuple] = []
        self._entities = {e["entity_id"]: e for e in entities}

    def entity(self, entity_id: str) -> dict | None:
        return self._entities.get(entity_id)

    async def call_service(self, domain, service, data, entity_id) -> None:
        self.calls.append((domain, service, data, entity_id))
        if self.fail is not None:
            raise self.fail


@pytest.fixture
def seen(monkeypatch):
    """The DB and the audit replaced by recorders; `seen.override` sets the entity's setting."""

    class Seen:
        def __init__(self) -> None:
            self.override: str | None = None
            self.audits: list[tuple] = []
            self.required: list[str] = []
            self.records: list[tuple] = []
            self.required_fails = False

    s = Seen()

    async def audit(who, decision, **kw):
        s.audits.append((decision.effect, decision.reason, kw.get("outcome")))

    async def audit_required(who, decision, **kw):
        if s.required_fails:
            raise AuditUnavailable
        s.required.append(kw["outcome"])

    monkeypatch.setattr(control, "audit", audit)
    monkeypatch.setattr(control, "audit_required", audit_required)
    monkeypatch.setattr(control, "worth_recording", lambda who, decision: True)
    monkeypatch.setattr(store, "overrides", lambda home_id: {"light.salon": s.override} if s.override else {})
    monkeypatch.setattr(store, "record_action", lambda *a: s.records.append(a))
    return s


async def _act(home, entity_id="light.salon", req=None, action="turn_on", params=None, confirm=False):
    req = req or _req()
    entity = await control.visible_entity(home, entity_id, req.kind, req.who)
    assert isinstance(entity, dict), entity
    return await control.act(home, entity, req, action, params, confirm)


async def test_ok_calls_ha_and_records_with_the_requester(seen):
    home = _Home(_light())
    req = _req(actor="device", client_id="movil", user_id="u1")
    result = await _act(home, req=req, params={"brightness_pct": 50})
    assert result == control.Result("ok")
    assert home.calls == [("light", "turn_on", {"brightness_pct": 50}, "light.salon")]
    assert seen.records == [("home", "device", "movil", "u1", "light.salon", "turn_on", "ok", None)]


async def test_an_entity_that_took_the_id_meanwhile_is_not_touched(seen):
    home = _Home({**_light(), "registry_id": "reg-otra"})
    before = {**_light(), "registry_id": "reg-1"}
    assert await control.act(home, before, _req(), "turn_on", None, True) == control.Result("not_found")
    assert home.calls == []


async def test_visible_entity_unavailable_and_not_found(seen):
    assert await control.visible_entity(_Home(status="syncing"), "light.salon", "admin", WHO) == (
        control.Result("ha_unavailable")
    )
    assert await control.visible_entity(_Home(), "light.nope", "admin", WHO) == control.Result(
        "not_found"
    )


async def test_not_exposed_is_not_found_for_limited_and_leaves_an_audit_deny(seen):
    home = _Home(_light(exposed=False))
    assert await control.visible_entity(home, "light.salon", "limited", WHO) == control.Result(
        "not_found"
    )
    assert seen.audits == [("deny", "not_exposed", None)]
    # Admin still sees it, and the policy says why.
    assert isinstance(await control.visible_entity(home, "light.salon", "admin", WHO), dict)
    assert seen.records == []


async def test_unsupported_action_is_counted_but_not_recorded(seen):
    home = _Home(_light())
    assert await _act(home, action="open_cover") == control.Result("unsupported_action")
    assert home.calls == [] and seen.records == []


async def test_invalid_params_names_the_field_never_the_value(seen):
    home = _Home(_light())
    result = await _act(home, params={"brightness_pct": "secret-value"})
    assert result == control.Result("invalid_params", field="brightness_pct", error="type")
    # A key that is not shaped like a parameter name is hidden behind `params`.
    result = await _act(home, params={"Not A Name!": 1})
    assert result == control.Result("invalid_params", field="params", error="unknown")
    assert home.calls == [] and seen.records == []


async def test_blocked_entity_is_denied_and_recorded(seen):
    seen.override = "blocked"
    home = _Home(_light())
    assert await _act(home) == control.Result("denied", reason="entity_blocked")
    assert home.calls == []
    assert [r[6:] for r in seen.records] == [("denied", "entity_blocked")]


async def test_limited_caller_on_a_not_exposed_entity_changed_mid_flight_is_not_found(seen):
    """The copy is read again after the setting: if exposure was lost in between, `not_found`."""
    entity = _light()
    home = _Home(entity)
    req = _req("limited")
    first = await control.visible_entity(home, "light.salon", req.kind, req.who)
    assert isinstance(first, dict)
    entity["exposed"] = False
    assert await control.act(home, first, req, "turn_on", None, False) == control.Result(
        "not_found"
    )
    assert home.calls == []


async def test_delicate_needs_confirm_and_is_audited_before_it_is_sent(seen):
    home = _Home(_lock())
    assert await _act(home, "lock.entrada", action="unlock") == control.Result(
        "confirmation_required"
    )
    assert home.calls == []
    assert await _act(home, "lock.entrada", action="unlock", confirm=True) == control.Result("ok")
    assert seen.required == ["executing"]  # sensitive: recorded before HA was called
    assert [c[1] for c in home.calls] == ["unlock"]


async def test_unrecordable_sensitive_act_is_not_sent(seen):
    seen.required_fails = True
    home = _Home(_lock())
    result = await _act(home, "lock.entrada", action="unlock", confirm=True)
    assert result == control.Result("audit_unavailable")
    assert home.calls == []
    assert [r[6] for r in seen.records] == ["audit_unavailable"]


async def test_confirm_only_counts_as_a_real_true(seen):
    home = _Home(_lock())
    assert await _act(home, "lock.entrada", action="unlock", confirm=1) == control.Result(  # type: ignore[arg-type]
        "confirmation_required"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("timeout", control.Result("ha_timeout")),
        ("closed", control.Result("ha_unavailable")),
        ("interrupted", control.Result("ha_unavailable")),
        ("not_found", control.Result("ha_action_failed", ha_code="not_found")),
        ("error", control.Result("ha_action_failed")),
        ("Bad Code!", control.Result("ha_action_failed")),
    ],
)
async def test_ha_failures_map_to_outcomes(seen, code, expected):
    home = _Home(_light(), fail=HaError(code))
    assert await _act(home) == expected
    assert len(seen.records) == 1


async def test_record_failure_does_not_change_the_result(seen, monkeypatch):
    def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "record_action", boom)
    assert await _act(_Home(_light())) == control.Result("ok")
