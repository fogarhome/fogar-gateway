# ruff: noqa: F811 — los fixtures de HA se importan de test_ha_control_api
"""La auditoría en las dos puertas que se cablean en la PR 1: las decisiones de HA y todo uso de la
`X-Admin-Token` (ADR de autorización, §2.7)."""

from datetime import datetime

from sqlmodel import Session, select

from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.db.models import AuditEventRecord, HomeActionRecord
from fogar_gateway.services import audit
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_ha_control_api import (  # noqa: F401 — fixtures de HA
    _act,
    _calls,
    house,
    member,
    owner,
    ready,
    tv,
)


def _events(db_engine) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord).order_by(AuditEventRecord.id)).all())


def _everything(row: AuditEventRecord) -> str:
    return " ".join(str(v) for v in row.model_dump().values())


# --- X-Admin-Token ---


def test_every_use_of_the_admin_token_is_audited(client, db_engine):
    machine = {"X-Admin-Token": ADMIN_TOKEN}
    assert client.get("/home", headers=machine).status_code == 200
    [row] = _events(db_engine)
    assert (row.action, row.level, row.effect, row.reason) == ("system.admin_token.use", "manage", "allow", None)
    assert (row.actor_kind, row.role, row.user_id, row.device_id, row.home_id, row.channel) == (
        "system", "owner", None, None, None, "http")
    assert (row.resource_type, row.resource_id) == ("route", "GET /home")
    assert row.trace_id
    import json

    assert json.loads(row.detail or "") == {"fp": fingerprint_key(ADMIN_TOKEN), "origin": "loopback"}
    # La huella sí; el token, en ninguna columna.
    assert ADMIN_TOKEN not in _everything(row)


def test_reads_with_the_admin_token_are_audited_too(client, db_engine):
    # Una lectura sin nada sensible: sigue dejando su fila (todo uso, también las lecturas).
    client.get("/system/services/tts", headers={"X-Admin-Token": ADMIN_TOKEN})
    assert [(r.action, r.resource_id) for r in _events(db_engine)] == [
        ("system.admin_token.use", "GET /system/services/tts")]


def test_one_row_per_request_however_many_dependencies_use_the_principal(client, db_engine):
    # /home/users usa el principal en el router, en la ruta y en `require_*`.
    client.get("/home/devices", headers={"X-Admin-Token": ADMIN_TOKEN})
    rows = [r for r in _events(db_engine) if r.action == "system.admin_token.use"]
    assert len(rows) == 1


def test_a_wrong_token_is_a_deny_row_without_anything_of_the_attempt(client, db_engine):
    r = client.get("/home", headers={"X-Admin-Token": "secreto-que-no-vale"})
    assert r.status_code == 401 and r.json()["detail"] == "Invalid admin token"
    [row] = _events(db_engine)
    assert (row.action, row.level, row.effect, row.reason) == (
        "system.admin_token.use", "manage", "deny", "invalid_credential")
    assert (row.actor_kind, row.role, row.user_id, row.device_id, row.channel) == (
        "unknown", "member", None, None, "http")
    assert (row.resource_type, row.resource_id) == ("route", "GET /home")
    import json

    assert json.loads(row.detail or "") == {"origin": "loopback"}  # sin huella
    assert "secreto-que-no-vale" not in _everything(row)
    assert fingerprint_key("secreto-que-no-vale") not in _everything(row)


def test_wrong_tokens_count_against_the_deny_limit(client, db_engine, monkeypatch):
    class _Fixed(datetime):  # un minuto fijo: sin que el reloj parta la prueba en dos minutos
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 4, 12, 0, 30, tzinfo=tz)

    monkeypatch.setattr(audit, "datetime", _Fixed)
    for _ in range(audit.DENY_ROWS_PER_MINUTE + 5):
        assert client.get("/home", headers={"X-Admin-Token": "otro"}).status_code == 401
    assert len(_events(db_engine)) == audit.DENY_ROWS_PER_MINUTE
    assert audit.counters["dropped_deny"] == 5


def test_a_request_without_credentials_leaves_no_token_row(client, db_engine, seed_client):
    assert client.get("/home").status_code == 401
    assert _events(db_engine) == []


def test_failing_to_audit_never_closes_the_recovery_door(client, db_engine, monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("texto que no debe salir")

    monkeypatch.setattr(audit, "record_audit", boom)
    r = client.get("/home", headers={"X-Admin-Token": ADMIN_TOKEN})
    assert r.status_code == 200
    assert audit.counters["failed"] == 1
    assert "texto que no debe salir" not in caplog.text


# --- Decisiones de HA ---


def test_ha_sensitive_act_and_denials_are_audited_operate_allowed_is_not(
    client, ready, owner, tv, db_engine
):
    # operate permitido por HTTP: sin fila en audit_events (sí en home_actions, como antes).
    assert _act(client, tv, "light.salon", "turn_on").status_code == 200
    assert _events(db_engine) == []

    # Un acto delicado de quien no es admin: deny, con el motivo fino.
    r = _act(client, tv, "cover.garaje", "open_cover")
    assert r.status_code == 403 and r.json()["detail"]["reason"] == "delicate_requires_admin"
    [denied] = _events(db_engine)
    assert (denied.action, denied.level, denied.effect, denied.reason, denied.outcome) == (
        "ha.entity.act.delicate", "sensitive", "deny", "insufficient_role", "denied")
    assert (denied.actor_kind, denied.role, denied.user_id, denied.device_id, denied.channel) == (
        "unknown", "member", None, "tele", "http")
    assert (denied.resource_type, denied.resource_id, denied.target) == (
        "ha_entity", "cover.garaje", "cover.open_cover")
    assert denied.trace_id and denied.duration_ms is not None

    # El admin: sin confirmar, y confirmando.
    assert _act(client, owner, "cover.garaje", "open_cover").status_code == 409
    assert _act(client, owner, "cover.garaje", "open_cover", confirm=True).status_code == 200
    # Confirmado: una fila `executing` ANTES de mandarlo a HA y otra con el resultado.
    asked, executing, done = _events(db_engine)[1:]
    assert (asked.effect, asked.reason, asked.outcome) == ("confirm", None, "confirmation_required")
    assert (executing.effect, executing.outcome) == ("confirm", "executing")
    assert executing.trace_id == done.trace_id
    assert (done.effect, done.outcome, done.actor_kind, done.role) == ("confirm", "ok", "person", "owner")
    assert done.device_id == "movil-sito" and done.user_id
    assert len({r.trace_id for r in _events(db_engine)}) == 3  # una traza por petición


def test_ha_decision_by_the_machine_shares_the_trace_with_its_token_row(client, ready, db_engine):
    r = _act(client, {"X-Admin-Token": ADMIN_TOKEN}, "cover.garaje", "open_cover", confirm=True)
    assert r.status_code == 200
    token_row, executing, act_row = _events(db_engine)
    assert executing.outcome == "executing" and executing.trace_id == token_row.trace_id
    assert token_row.action == "system.admin_token.use" and act_row.action == "ha.entity.act.delicate"
    assert token_row.trace_id == act_row.trace_id
    assert token_row.resource_id == "POST /home/ha/entities/{entity_id:path}/actions"  # la plantilla
    assert (act_row.actor_kind, act_row.effect, act_row.outcome) == ("system", "confirm", "ok")


def test_a_sensitive_act_is_audited_before_it_runs_and_not_run_if_it_cannot_be(
    client, ready, owner, monkeypatch
):
    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(audit, "record_audit", boom)
    r = _act(client, owner, "cover.garaje", "open_cover", confirm=True)
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}
    assert _calls(ready) == []  # HA no recibió la orden
    assert audit.counters["failed"] >= 1
    # Lo que no es sensible no depende de la auditoría: se ejecuta aunque falle.
    assert _act(client, owner, "light.salon", "turn_on").status_code == 200
    assert len(_calls(ready)) == 1


def test_ha_blocked_entity_is_audited_with_its_reason(client, ready, owner, db_engine):
    assert client.put(
        "/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=owner
    ).status_code == 200
    assert _act(client, owner, "light.salon", "turn_on").status_code == 403
    # La orden denegada, y antes el ajuste (un `manage`: su fila va en la transacción del cambio).
    policy, row = _events(db_engine)
    assert (policy.action, policy.effect, policy.target) == ("ha.policies.set", "allow", "blocked")
    assert (policy.resource_type, policy.resource_id) == ("ha_entity", "light.salon")
    assert (row.effect, row.reason, row.level) == ("deny", "entity_blocked", "operate")


def test_ha_home_actions_is_still_written_as_before(client, ready, owner, tv, db_engine):
    _act(client, tv, "light.salon", "turn_on")
    _act(client, tv, "cover.garaje", "open_cover")
    with Session(db_engine) as s:
        rows = s.exec(select(HomeActionRecord).order_by(HomeActionRecord.id)).all()
    assert [(r.outcome, r.reason) for r in rows] == [("ok", None), ("denied", "delicate_requires_admin")]
    assert len(client.get("/home/ha/actions", headers=owner).json()["actions"]) == 2


def test_ha_audit_failure_does_not_change_the_answer(client, ready, tv, db_engine, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(audit, "record_audit", boom)
    r = _act(client, tv, "cover.garaje", "open_cover")
    assert r.status_code == 403 and r.json()["detail"]["reason"] == "delicate_requires_admin"
    assert audit.counters["failed"] == 1


# --- PR 3: lo que antes no dejaba fila ---


def test_an_entity_that_is_not_visible_leaves_a_not_exposed_deny(client, ready, member, db_engine):
    # `light.taller` no está expuesta a Assist: para un `limited` no existe (404, sin sondear)...
    r = _act(client, member, "light.taller", "turn_on")
    assert r.status_code == 404 and r.json()["detail"] == {"code": "entity_not_found"}
    # ...pero la auditoría guarda quién lo intentó (quien llama no lo ve).
    [row] = [e for e in _events(db_engine) if e.action == "ha.entity.act"]
    assert (row.effect, row.reason, row.resource_type, row.resource_id) == (
        "deny", "not_exposed", "ha_entity", "light.taller")
    assert row.actor_kind == "person"
    with Session(db_engine) as s:  # y el registro de acciones sigue sin fila (no sondear 422 vs 404)
        assert s.exec(select(HomeActionRecord)).all() == []


def test_controls_without_home_control_answer_200_with_missing_scope_and_no_deny(
    client, ready, admin_headers, db_engine
):
    r = client.post("/home/devices", json={"name": "Panel", "scopes": ["conversations:write", "home:read"]},
                    headers=admin_headers)
    panel = {"authorization": f"Bearer {r.json()['client_key']}"}
    r = client.get("/home/ha/controls", headers=panel)
    assert r.status_code == 200  # el `missing_scope` va en la respuesta: no es un acceso denegado
    reasons = {row["reason"] for rows in r.json()["entities"].values() for row in rows}
    assert reasons == {"missing_scope"}
    assert [e for e in _events(db_engine) if e.effect == "deny"] == []
