# ruff: noqa: F811 — los fixtures `http` y `people` se importan de test_notify_device
"""`/automations`, `/notices` y sus eventos, con la app real (reloj incluido). Solo texto sintético."""

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session, select

from fogar_gateway.api.web_routes import API_PREFIXES
from fogar_gateway.db.models import (
    AuditEventRecord,
    AutomationRecord,
    ConversationRecord,
    MembershipRecord,
    NoticeRecord,
)
from fogar_gateway.services import events as ev
from fogar_gateway.services.departures import _erase_person
from fogar_gateway.services.orchestration import OrchestratorError
from fogar_gateway.services.reconnection import ConnectionState
from fogar_gateway.services.tools import plugin_link
from tests.fakes.speech import FakeTts
from tests.integration.conftest import VALID_KEY
from tests.integration.test_notify_device import (  # noqa: F401
    _login,
    http,
    people,
)

HOME = {"authorization": f"Bearer {VALID_KEY}"}
SECRET = "texto-sintetico-centinela"


@pytest.fixture
def ana(http, people, seed_client):
    return _login(http, "ana", "Mac")[1]


@pytest.fixture
def sito(http, people):
    return _login(http, "sito", "Mac")[1]


def _timer(http, auth, request_id="r1", **body):
    return http.post("/automations", headers=auth,
                     json={"kind": "timer", "in_s": 600, "request_id": request_id, **body})


def _fire(http, auth, **body) -> dict:
    """Crea uno de un segundo, espera al reloj de verdad y devuelve su aviso."""
    known = {n["id"] for n in http.get("/notices", headers=auth).json()["notices"]}
    assert _timer(http, auth, f"f{time.monotonic_ns()}", in_s=1, **body).status_code == 201
    for _ in range(100):
        new = [n for n in http.get("/notices", headers=auth).json()["notices"] if n["id"] not in known]
        if new:
            return new[0]
        time.sleep(0.05)
    raise AssertionError("el aviso no llegó")


def test_create_list_and_cancel(http, ana):
    r = _timer(http, ana, text="pasta")
    assert r.status_code == 201
    created = r.json()
    assert created["owner"] == "person" and created["device"]["self"] is True
    again = _timer(http, ana, text="pasta")
    assert again.status_code == 200 and again.json() == created
    body = http.get("/automations", headers=ana).json()
    assert body["automations"] == [created] and body["timezone"] is None and body["now"].endswith("Z")
    path = f"/automations/{created['id']}"
    assert http.delete(path, headers=ana).status_code == 204
    assert http.delete(path, headers=ana).status_code == 204
    assert http.get("/automations", headers=ana).json()["automations"] == []


def test_the_same_request_id_of_two_people_are_two(http, ana, sito):
    one, two = _timer(http, ana).json(), _timer(http, sito).json()
    assert one["id"] != two["id"]
    assert [a["id"] for a in http.get("/automations", headers=ana).json()["automations"]] == [one["id"]]


@pytest.mark.parametrize("raw", [
    b"", b"{", b"[]", b"null", b"\xff\xfe\x00", b"[" * 100_000,
    b'{"kind":"timer","in_s":5}',
    b'{"kind":"timer","in_s":5,"request_id":""}',
    b'{"kind":"timer","in_s":5,"request_id":7}',
    b'{"kind":"timer","in_s":5,"request_id":"\\ud800"}',
    b'{"kind":"timer","in_s":NaN,"request_id":"a"}',
    b'{"kind":"timer","in_s":5,"request_id":"a","conversation":["x"]}',
    b'{"kind":"timer","in_s":5,"request_id":"a","owner":"home"}',
])
def test_a_bad_body_is_one_stable_code(http, ana, raw):
    r = http.post("/automations", content=raw, headers={**ana, "content-type": "application/json"})
    assert (r.status_code, r.json()) == (422, {"detail": "invalid_automation"})


def test_errors_and_timezone(http, ana, admin_headers):
    tomorrow = (datetime.now(UTC) + timedelta(days=2)).replace(hour=9, minute=0, second=0)
    body = {"kind": "reminder", "text": "a", "at": tomorrow.strftime("%Y-%m-%dT%H:%M:%S"),
            "request_id": "r"}

    def post(**kw):
        r = http.post("/automations", json={**body, **kw}, headers=ana)
        return r.status_code, r.json()

    assert post() == (409, {"detail": "timezone_not_set"})
    assert http.patch("/home", json={"timezone": "Etc/GMT-1"}, headers=admin_headers).status_code == 200
    assert post(at="2020-01-01T00:00:00") == (422, {"detail": "in_the_past"})
    status, created = post()
    assert status == 201 and created["next_at"] == tomorrow.strftime("%Y-%m-%dT08:00:00Z")
    # Cambiar la zona mueve la hora: siguen siendo las 9 de la casa.
    assert http.patch("/home", json={"timezone": "Etc/GMT+3"}, headers=admin_headers).status_code == 200
    listed = http.get("/automations", headers=ana).json()
    assert listed["timezone"] == "Etc/GMT+3"
    assert listed["automations"][0]["next_at"] == tomorrow.strftime("%Y-%m-%dT12:00:00Z")


def test_unknown_paths_are_json_not_the_panel():
    assert {"automations", "notices"} <= API_PREFIXES


def test_who_may_call(http, ana, admin_headers, db_engine):
    calls = [("GET", "/automations"), ("POST", "/automations"), ("DELETE", "/automations/x"),
             ("GET", "/notices"), ("POST", "/notices/x/seen"), ("POST", "/notices/x/snooze"), ("POST", "/notices/x/speech")]
    for method, path in calls:
        assert http.request(method, path).status_code == 401
        r = http.request(method, path, headers=admin_headers)
        assert (r.status_code, r.json()) == (403, {"detail": "device_required"}), path
    reader = http.post("/auth/login", json={
        "username": "ana", "password": "contraseña larga", "device_name": "lee",
        "scopes": ["conversations:read"]}).json()
    auth = {"authorization": f"Bearer {reader['token']}"}
    assert http.get("/automations", headers=auth).status_code == 200
    for method, path in calls:
        if method != "GET":
            assert http.request(method, path, headers=auth).json() == {"detail": "missing_scope"}
    for method, path in (("DELETE", "/automations/x"), ("POST", "/notices/x/seen"),
                         ("POST", "/notices/x/speech")):
        assert http.request(method, path, headers=ana).status_code == 404


def test_private_never_leaves_its_person(http, ana, sito):
    """Ni para el dueño de la casa, ni para un aparato del hogar, ni por el id."""
    created = _timer(http, ana, text=SECRET).json()
    notice = _fire(http, ana, text=SECRET)
    for auth in (sito, HOME):
        assert SECRET not in http.get("/automations", headers=auth).text
        assert SECRET not in http.get("/notices", headers=auth).text
        r = http.delete(f"/automations/{created['id']}", headers=auth)
        assert (r.status_code, r.json()) == (404, {"detail": "automation_not_found"})
        for action in ("seen", "speech"):
            r = http.post(f"/notices/{notice['id']}/{action}", headers=auth)
            assert (r.status_code, r.json()) == (404, {"detail": "notice_not_found"})
    assert [a["id"] for a in http.get("/automations", headers=ana).json()["automations"]] == [created["id"]]


def test_the_conversation_decides_whose_it_is(http, ana, sito):
    common = http.post("/conversations", json={}, headers=HOME).json()["id"]
    private = http.post("/conversations", json={}, headers=sito).json()["id"]
    r = _timer(http, ana, conversation=common)
    assert r.status_code == 201 and (r.json()["owner"], r.json()["conversation"]) == ("home", common)
    assert len(http.get("/automations", headers=HOME).json()["automations"]) == 1
    for unseen in (private, "no-existe"):
        r = _timer(http, ana, "r2", conversation=unseen)
        assert (r.status_code, r.json()) == (404, {"detail": "Conversation not found"})


def test_common_of_an_agent_the_person_may_not_use(http, ana, people, db_engine):
    common = http.post("/conversations", json={}, headers=HOME).json()["id"]
    created = _timer(http, HOME, conversation=common).json()
    with Session(db_engine) as s:
        s.get_one(MembershipRecord, (people["ana"], "home")).allowed_agents = json.dumps(["otro"])
        assert s.get_one(ConversationRecord, common).agent != "otro"
        s.commit()
    assert http.get("/automations", headers=ana).json()["automations"] == []
    assert http.delete(f"/automations/{created['id']}", headers=ana).status_code == 404


def test_it_fires_reaches_events_and_is_seen_from_another_device(
    http, ana, sito, db_engine, monkeypatch
):
    phone = _login(http, "ana", "Móvil")[1]
    monkeypatch.setattr(ev, "STREAM_MAX_S", 0.2)
    last = {}  # abrirlo una vez crea el búfer de cada aparato
    for name, auth in (("ana", ana), ("phone", phone), ("sito", sito), ("home", HOME)):
        ids = [line[4:] for line in http.get("/events", headers=auth).text.splitlines()
               if line.startswith("id: ")]
        last[name] = ids[-1] if ids else "0"
    notice = _fire(http, ana, text="pasta")
    with Session(db_engine) as s:
        assert notice["automation_id"] == s.exec(select(AutomationRecord.id)).one()
    assert notice["ring"] is True and notice["late"] is False and notice["text"] == "pasta"
    path = f"/notices/{notice['id']}/seen"
    assert http.post(path, headers=phone).status_code == 204
    assert http.post(path, headers=ana).status_code == 204  # a la vez en dos: el segundo no rompe
    assert http.get("/notices", headers=ana).json()["notices"] == []
    got = {}
    for name, auth in (("ana", ana), ("phone", phone), ("sito", sito), ("home", HOME)):
        text = http.get("/events", headers={**auth, "last-event-id": last[name]}).text
        got[name] = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]
        got[name] = [e for e in got[name] if e["type"].startswith(("notice", "automations"))]
    kinds = ["automations_changed", "notice", "automations_changed", "notice_seen"]
    assert [e["type"] for e in got["ana"]] == [e["type"] for e in got["phone"]] == kinds
    assert got["ana"][1]["notice"]["automation_id"] == notice["automation_id"]
    assert (got["ana"][1]["notice"]["ring"], got["phone"][1]["notice"]["ring"]) == (True, False)
    assert got["ana"][3] == {"type": "notice_seen", "id": notice["id"]}
    assert got["sito"] == got["home"] == []


def test_snooze(http, ana, sito):
    notice = _fire(http, ana, text="pasta")
    path, body = f"/notices/{notice['id']}/snooze", {"in_s": 600, "request_id": "s"}
    for auth in (sito, HOME):
        r = http.post(path, json=body, headers=auth)
        assert (r.status_code, r.json()) == (404, {"detail": "notice_not_found"})
    for bad in ({}, {"in_s": 600}, {"request_id": "s"}, {**body, "text": "x"}, {**body, "in_s": 0}, []):
        r = http.post(path, json=bad, headers=ana)
        assert (r.status_code, r.json()) == (422, {"detail": "invalid_automation"}), bad
    r = http.post(path, json=body, headers=ana)
    assert r.status_code == 201 and (r.json()["text"], r.json()["owner"]) == ("pasta", "person")
    again = http.post(path, json=body, headers=ana)
    assert (again.status_code, again.json()) == (200, r.json())
    r = http.post(path, json={**body, "request_id": "otro"}, headers=ana)
    assert (r.status_code, r.json()) == (409, {"detail": "notice_seen"})


def test_speech_says_the_text_or_that_the_timer_ended(http, ana):
    tts = FakeTts()
    http.app.state.speech = SimpleNamespace(stt=None, tts=tts)
    for text, said in (("pasta", "pasta"), ("", "Ha terminado el temporizador")):
        notice = _fire(http, ana, text=text)
        r = http.post(f"/notices/{notice['id']}/speech", headers=ana)
        assert r.status_code == 200 and r.content
        assert tts.streams[-1].text == [said]
    http.app.state.speech = SimpleNamespace(stt=None, tts=FakeTts(up=False))
    r = http.post(f"/notices/{notice['id']}/speech", headers=ana)
    assert (r.status_code, r.json()) == (503, {"detail": "tts_unavailable"})


def test_deleting_the_person_deletes_what_was_theirs(http, ana, people, admin_headers, db_engine):
    _timer(http, ana)
    _fire(http, ana)
    assert http.delete(f"/home/users/{people['ana']}", headers=admin_headers).status_code == 204
    _erase_person(people["ana"])
    with Session(db_engine) as s:
        assert s.exec(select(AutomationRecord)).all() == [] == s.exec(select(NoticeRecord)).all()


def test_the_text_is_in_no_log_nor_audit(http, ana, db_engine, caplog):
    caplog.set_level(logging.DEBUG)
    created = _timer(http, ana, text=SECRET).json()
    _timer(http, ana, "malo", text=SECRET, in_s="x")
    notice = _fire(http, ana, text=SECRET)
    http.post(f"/notices/{notice['id']}/seen", headers=ana)
    http.delete(f"/automations/{created['id']}", headers=ana)
    for _ in range(100):  # el disparo se apunta justo después de enseñar el aviso
        with Session(db_engine) as s:
            rows = s.exec(select(AuditEventRecord)).all()
        if "automations.fired" in {r.action for r in rows}:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("el disparo no se apuntó")
    assert SECRET not in "".join(r.model_dump_json() for r in rows)
    assert SECRET not in caplog.text


def _order(http, auth, request_id="o1", **body):
    return http.post("/automations", headers=auth, json={
        "kind": "order", "name": "Correo", "text": SECRET, "every_h": 6, "request_id": request_id, **body})


def test_an_order_from_creation_to_its_notice(http, ana, sito, mock_registry, monkeypatch):
    monkeypatch.setattr(plugin_link, "REQUEST_TIMEOUT_S", 0.1)  # aquí no hay plugin que conteste
    mock_registry.state = ConnectionState.CONNECTED
    mock_registry.send = AsyncMock(side_effect=OrchestratorError("orchestrator_error"))
    created = _order(http, ana, options={"card": "sticky"})
    assert created.status_code == 201, created.text
    order = created.json()
    assert (order["name"], order["every_h"], order["status"], order["run"]) == ("Correo", 6, "active", None)
    assert _order(http, ana, options={"card": "sticky"}).status_code == 200
    path = f"/automations/{order['id']}"
    r = http.patch(path, headers=ana, json={"options": {"voice": "short"}, "every_h": 12})
    assert r.status_code == 200 and r.json()["every_h"] == 12
    assert r.json()["options"] == {
        "notify": "always", "voice": "short", "card": "sticky", "permission": "wait", "chat": "same"}
    assert http.patch(path, headers=ana, json={"paused": True}).json()["pause_reason"] == "person"
    assert http.patch(path, headers=ana, json={"paused": False}).json()["status"] == "active"
    for call in (http.patch(path, headers=sito, json={"name": "x"}), http.post(f"{path}/run", headers=sito),
                 http.post(f"{path}/continue", headers=sito), http.delete(path, headers=sito)):
        assert (call.status_code, call.json()) == (404, {"detail": "automation_not_found"})
    r = http.post(f"{path}/continue", headers=ana)
    assert (r.status_code, r.json()) == (409, {"detail": "order_not_waiting"})
    assert http.post(f"{path}/run", headers=ana).json()["run"]["status"] == "pending"
    for _ in range(100):
        if notices := http.get("/notices", headers=ana).json()["notices"]:
            break
        time.sleep(0.05)
    assert [(n["kind"], n["text"], n["outcome"], n["card"]) for n in notices] == [
        ("order", "Correo", "failed", "sticky")]
    sent = mock_registry.send.call_args.args[0]
    assert "Correo" in sent and SECRET in sent
    assert http.get("/notices", headers=sito).json()["notices"] == []
    assert http.get("/notices", headers=HOME).json()["notices"] == []


def test_what_an_order_does_not_admit_over_http(http, ana):
    for body, code, detail in (
        ({"options": {"voice": "loud"}}, 422, "invalid_automation"),
        ({"agent": 3}, 422, "invalid_automation"),
        ({"agent": "../otro"}, 422, "agent_not_available"),
        ({"every_h": 0}, 422, "invalid_automation"),
    ):
        r = _order(http, ana, "bad", **body)
        assert (r.status_code, r.json()) == (code, {"detail": detail})
    r = _order(http, HOME, "casa")
    assert (r.status_code, r.json()) == (422, {"detail": "private_only"})
    r = http.patch("/automations/nada", headers=ana, content=b"{")
    assert (r.status_code, r.json()) == (422, {"detail": "invalid_automation"})
