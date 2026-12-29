"""Eliminar una conversación (gateway real, OpenClaw falso): la sesión se purga, la fila se borra solo si
OpenClaw lo confirma y nada vuelve a crear la sesión."""

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, col, select

from fogar_gateway.db.models import (
    AuditEventRecord,
    AutomationRecord,
    ClientRecord,
    ConversationRecord,
)
from fogar_gateway.services import conversation_deletion as deletion
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.conversations import ConversationService, session_key_for
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.orchestration import OrchestratorError
from tests.integration.harness.conftest import assert_turns_paired, of_type
from tests.integration.harness.test_conversations import _login, closed_by_gateway, run_turn, said


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(deletion, "_READ_AGAIN_S", 0.01)
    monkeypatch.setattr(deletion, "PURGE_TIMEOUT_S", 0.5)
    monkeypatch.setattr(deletion, "RESUME_DELAY_S", 0, raising=False)


@pytest.fixture
async def me(harness):
    """Una persona (dueña del hogar o miembro, según quien llegue antes) con su sesión iniciada."""
    return await _login(harness)


def http(harness, session) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{harness.port}", timeout=20,
        headers={"authorization": f"Bearer {session['token']}"},
    )


async def delete(harness, session, conv_id) -> tuple[int, str | None]:
    async with http(harness, session) as c:
        r = await c.delete(f"/conversations/{conv_id}")
    return r.status_code, r.json()["detail"] if r.content else None


async def created(harness, session) -> str:
    async with http(harness, session) as c:
        r = await c.post("/conversations", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def row(db_engine, conv_id) -> ConversationRecord | None:
    with Session(db_engine) as s:
        return s.get(ConversationRecord, conv_id)


async def until(cond, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def test_delete_with_a_turn_running_and_two_devices_open(harness, me, db_engine):
    """La del día, abierta a la vez por el que no pidió ninguna y por otro que la pidió."""
    today = await harness.connect(handshake={"token": me["token"]})
    conv, key = today.ready["conversation"]["id"], harness.session_key(today)
    chosen = await harness.connect(handshake={"token": me["token"], "conversation": conv})
    await today.send({"type": "send", "text": "hold"})
    for c in (today, chosen):
        await c.collect(lambda m: bool(of_type(m, "turn_start")))

    assert await delete(harness, me, conv) == (204, None)
    closed = await closed_by_gateway(chosen)
    assert (closed.rcvd.code, [e["reason"] for e in of_type(chosen.messages, "turn_end")]) == (4100, ["closed"])
    assert_turns_paired(chosen.messages)

    assert row(db_engine, conv) is None and key not in harness.openclaw.sessions
    assert [a["runId"] for a in harness.openclaw.aborts]  # el turno se paró
    # El que estaba en ella por ser la del día sigue, en otra.
    msgs = await run_turn(today, "hola", ends=2)  # y el del turno que se cortó
    ends = of_type(today.messages, "turn_end")
    assert [e["reason"] for e in ends] == ["closed", "done"]
    assert_turns_paired(today.messages)
    new = of_type(msgs, "turn_start")[-1]["conversation"]
    assert new != conv and said(harness, session_key_for("main", new)) == ["hola"]
    assert key not in harness.openclaw.sessions
    assert await delete(harness, me, conv) == (404, "Conversation not found")


async def test_openclaw_off_leaves_it_usable(harness, me, db_engine, monkeypatch):
    conv = await created(harness, me)
    client = await harness.connect(handshake={"token": me["token"], "conversation": conv})
    await run_turn(client, "hola")
    from fogar_gateway.services.reconnection import ConnectionState
    monkeypatch.setattr(harness.app.state.openclaw._health, "state", ConnectionState.RECONNECTING)
    assert await delete(harness, me, conv) == (503, "orchestrator_unavailable")
    monkeypatch.undo()
    assert row(db_engine, conv).deleting_at is None
    await run_turn(client, "sigo")  # nadie la cerró
    assert said(harness, harness.session_key(client)) == ["hola", "sigo"]


@pytest.mark.parametrize(("mode", "answer"), [
    ("INVALID_REQUEST", (502, "orchestrator_error")),  # un OpenClaw sin `purge`
    ("changed", (502, "orchestrator_error")),
    ("FORBIDDEN", (503, "orchestrator_admin_required")),
])
async def test_a_sure_refusal_reopens_it(harness, me, db_engine, mode, answer):
    conv = await created(harness, me)
    harness.openclaw.add_session(session_key_for("main", conv))
    harness.openclaw.delete_mode = mode
    assert await delete(harness, me, conv) == answer
    assert row(db_engine, conv).deleting_at is None
    client = await harness.connect(handshake={"token": me["token"], "conversation": conv})
    assert of_type(await run_turn(client, "hola"), "turn_end")[0]["reason"] == "done"


async def test_without_admin_nothing_is_touched(harness, me, db_engine):
    conv = await created(harness, me)
    client = await harness.connect(handshake={"token": me["token"], "conversation": conv})
    harness.app.state.openclaw_access.scopes = ["operator.read", "operator.write"]
    assert await delete(harness, me, conv) == (503, "orchestrator_admin_required")
    assert harness.openclaw.deletes == []
    assert of_type(await run_turn(client, "hola"), "turn_end")[0]["reason"] == "done"


@pytest.mark.parametrize("bad", [{}, {"messages": []}, {"messages": [], "sessionInfo": {}}])
async def test_an_incomplete_read_deletes_nothing(harness, me, db_engine, monkeypatch, bad):
    conv = await created(harness, me)
    openclaw = harness.app.state.openclaw
    real = openclaw.request

    async def request(method, params, timeout=10.0):
        return bad if method == "chat.history" else await real(method, params, timeout)

    monkeypatch.setattr(openclaw, "request", request)
    assert await delete(harness, me, conv) == (503, "orchestrator_unavailable")
    assert harness.openclaw.deletes == [] and row(db_engine, conv).deleting_at is None


async def test_one_of_an_agent_openclaw_no_longer_has(harness, me, db_engine, monkeypatch):
    """Entonces su `sessionInfo` no trae `sessionId` (2026.12.22), y la purga dice `already-absent`."""
    conv = await created(harness, me)
    openclaw, key = harness.app.state.openclaw, session_key_for("main", conv)
    real = openclaw.request

    async def request(method, params, timeout=10.0):
        if method == "chat.history":
            return {"sessionKey": key, "messages": [], "sessionInfo": {"key": key}}
        return await real(method, params, timeout)

    monkeypatch.setattr(openclaw, "request", request)
    assert await delete(harness, me, conv) == (204, None)
    assert row(db_engine, conv) is None


async def test_session_changed_is_read_again_and_retried_once(harness, me, db_engine):
    conv = await created(harness, me)
    harness.openclaw.add_session(session_key_for("main", conv))
    harness.openclaw.changed_once = True
    assert await delete(harness, me, conv) == (204, None)
    assert len(harness.openclaw.deletes) == 2 and row(db_engine, conv) is None


@pytest.mark.parametrize("mode", ["hang", "hang-after", "weird", "UNAVAILABLE"])
async def test_an_unknown_outcome_stays_closed_until_repeated(harness, me, db_engine, mode):
    conv = await created(harness, me)
    key = session_key_for("main", conv)
    harness.openclaw.add_session(key)
    harness.openclaw.delete_mode = mode
    assert await delete(harness, me, conv) == (503, "conversation_delete_unconfirmed")
    assert row(db_engine, conv).deleting_at is not None
    sends = len(harness.openclaw.calls)
    async with http(harness, me) as c:
        r = await c.post(f"/conversations/{conv}/messages", json={"text": "hola"})
        assert (r.status_code, r.json()["detail"]) == (409, "conversation_deleting")
        assert (await c.put(f"/conversations/{conv}/archive")).status_code == 409
        assert (await c.put(f"/conversations/{conv}/group", json={"group": "x"})).status_code == 409
        r = await c.post("/v1/chat/completions", headers={"x-fogar-conversation": conv},
                         json={"messages": [{"role": "user", "content": "hola"}]})
        assert r.status_code == 404
        assert conv in [x["id"] for x in (await c.get("/conversations")).json()]  # para repetirlo
    gone = await harness.open(handshake={"token": me["token"], "conversation": conv})
    assert (await closed_by_gateway(gone)).rcvd.code == 4100
    assert len(harness.openclaw.calls) == sends
    # Tras un reinicio sigue cerrada.
    again = ConversationService(db_engine)
    await again.load()
    assert key in again.index.sealed and again.index.get(key) is None
    # Un rechazo seguro no la reabre: del intento anterior no se sabe.
    harness.openclaw.delete_mode = "INVALID_REQUEST"
    assert (await delete(harness, me, conv))[0] == 502
    assert row(db_engine, conv).deleting_at is not None
    harness.openclaw.delete_mode = None
    assert await delete(harness, me, conv) == (204, None)
    assert row(db_engine, conv) is None


async def test_no_writer_recreates_the_session(harness, me, db_engine):
    """La última puerta: aunque alguien conserve la conversación, el cliente de OpenClaw no le escribe."""
    conv = await created(harness, me)
    key = session_key_for("main", conv)
    assert await delete(harness, me, conv) == (204, None)
    openclaw = harness.app.state.openclaw
    with pytest.raises(OrchestratorError, match="conversation_deleting"):
        await openclaw.send("hola", key)
    with pytest.raises(RuntimeError, match="conversation_deleting"):
        await openclaw.request("sessions.patch", {"key": key, "autoLabel": "x"})
    assert key not in harness.openclaw.sessions


async def test_a_message_in_flight_is_waited_for_and_stopped(harness, me, db_engine):
    conv = await created(harness, me)
    key = session_key_for("main", conv)
    harness.openclaw.queue, harness.openclaw.ack_delay = True, 0.3
    async with http(harness, me) as c:
        post = asyncio.create_task(c.post(f"/conversations/{conv}/messages", json={"text": "hold"}))
        await until(lambda: key in harness.openclaw.sessions)
        assert await delete(harness, me, conv) == (204, None)
        assert (await post).status_code == 202
    assert [a["runId"] for a in harness.openclaw.aborts] and key not in harness.openclaw.sessions


async def test_twice_at_once_and_a_client_that_leaves(harness, me, db_engine, monkeypatch):
    monkeypatch.setattr(deletion, "PURGE_TIMEOUT_S", 10)
    first, second = await created(harness, me), await created(harness, me)
    results = await asyncio.gather(*(delete(harness, me, first) for _ in range(2)))
    assert results == [(204, None)] * 2 and len(harness.openclaw.deletes) == 1

    openclaw = harness.app.state.openclaw
    real, reached = openclaw.request, asyncio.Event()

    async def slow(method, params, timeout=10.0):
        if method == "sessions.delete":
            reached.set()
            await asyncio.sleep(0.3)
        return await real(method, params, timeout)

    monkeypatch.setattr(openclaw, "request", slow)
    async with http(harness, me) as c:
        with pytest.raises(httpx.ReadTimeout):
            await c.delete(f"/conversations/{second}", timeout=0.15)
    await until(lambda: row(db_engine, second) is None)


async def test_deleted_during_the_handshake(harness, me, db_engine, monkeypatch):
    from fogar_gateway.services.bridge import FogarBridge
    conv = await created(harness, me)
    real = FogarBridge.health_check
    deleted: list = []

    async def check(self):
        live = await real(self)
        if not deleted:
            deleted.append(1)
            state = harness.app.state
            c = await state.conversations.get(conv)

            async def record() -> None: ...

            assert await state.conversation_deletion.delete(c, record) is None
        return live

    monkeypatch.setattr(FogarBridge, "health_check", check)
    client = await harness.open(handshake={"token": me["token"], "conversation": conv})
    assert (await closed_by_gateway(client)).rcvd.code == 4100
    assert of_type(client.messages, "ready") == []


async def test_who_may_delete_and_its_audit(harness, me, db_engine):
    """`me` es quien creó el hogar por la máquina: aquí, un miembro."""
    with Session(db_engine) as s:
        s.add(ConversationRecord(id="casa", client_id="c-home", agent="main",
                                 session_key="agent:main:fogar-casa", kind="created"))
        s.add(ClientRecord(id="c-home", name="Salón", key_hash=hash_key("k-home-0123456789"), is_active=True))
        s.commit()
    from fogar_gateway.db.models import MembershipRecord
    mine = await created(harness, me)
    async with harness.admin() as admin:
        r = await admin.delete(f"/conversations/{mine}")
        assert (r.status_code, r.json()["detail"]) == (403, "user_required")
    other = await _login(harness, "joan")
    with Session(db_engine) as s:
        for m in s.exec(select(MembershipRecord)).all():
            m.role = "admin" if m.user_id == other["user"]["id"] else "member"
        s.commit()
    assert await delete(harness, other, mine) == (404, "Conversation not found")  # ni un administrador
    assert (await delete(harness, me, "casa"))[0] == 403
    assert await delete(harness, {"token": "k-home-0123456789"}, "casa") == (403, "missing_scope")
    assert row(db_engine, "casa") is not None and harness.openclaw.deletes == []
    with Session(db_engine) as s:
        s.get(ClientRecord, other["client_id"]).scopes = '["conversations:write", "home:admin"]'
        s.commit()
    assert await delete(harness, other, "casa") == (204, None)
    assert await delete(harness, me, mine) == (204, None)
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(
            col(AuditEventRecord.action).in_(("conversations.delete", "conversations.home.delete")),
            AuditEventRecord.effect == "allow",
        )).all()
        assert {(a.action, a.user_id, a.resource_id) for a in rows} == {
            ("conversations.home.delete", other["user"]["id"], "casa"),
            ("conversations.delete", me["user"]["id"], mine),
        }


async def test_what_was_scheduled_from_it_keeps_going_without_it(harness, me, db_engine):
    from datetime import UTC, datetime, timedelta
    with Session(db_engine) as s:
        s.add(ClientRecord(id="c-home", name="Salón", key_hash=hash_key("k"), is_active=True))
        s.add(ConversationRecord(id="casa", client_id="c-home", agent="infantil",
                                 session_key="agent:infantil:fogar-casa", kind="created"))
        s.commit()
        s.add(AutomationRecord(id="a1", home_id="home", conversation_id="casa", kind="reminder", text="pan",
                               next_at=datetime.now(UTC) + timedelta(hours=1), request_key="r1"))
        s.commit()
    state = harness.app.state
    conv = await state.conversations.get("casa")

    async def record() -> None: ...

    assert await state.conversation_deletion.delete(conv, record) is None
    from fogar_gateway.services.automations import Viewer
    none = frozenset({None})
    assert await state.automations.list_active(Viewer("home", none, frozenset({"main"}))) == []
    (left,) = await state.automations.list_active(Viewer("home", none))
    assert (left.text, left.conversation_id, left.agent) == ("pan", None, "infantil")


async def test_the_event_goes_only_to_who_saw_it(harness, me):
    """También suelta su canal: `/events` no lo mantiene vivo."""
    other = await _login(harness, "joan")
    conv, seen = await created(harness, me), {}

    async def listen(session, ready):
        got = seen.setdefault(session["client_id"], [])
        async with http(harness, session) as c, c.stream("GET", "/events") as r:
            async for line in r.aiter_lines():
                if line.startswith("data: "):
                    got.append(json.loads(line[6:]))
                    ready.set()

    readies = [asyncio.Event(), asyncio.Event()]
    tasks = [asyncio.create_task(listen(s, e)) for s, e in zip((me, other), readies, strict=True)]
    try:
        for ready in readies:
            await asyncio.wait_for(ready.wait(), 5)
        async with http(harness, me) as c:
            await c.post(f"/conversations/{conv}/messages", json={"text": "hold"})
        assert await delete(harness, me, conv) == (204, None)
        await until(lambda: any(e["type"] == "conversation_deleted" for e in seen[me["client_id"]]))
        mine = [e for e in seen[me["client_id"]] if e["type"] != "message"]
        assert mine[-1] == {"type": "conversation_deleted", "conversation": conv}
        assert [e["type"] for e in mine].count("turn_end") == [e["type"] for e in mine].count("turn_start") == 1
        assert not [e for e in seen[other["client_id"]] if e.get("conversation") == conv]
        assert harness.app.state.channel_hub.get(session_key_for("main", conv)) is None
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_a_message_waiting_behind_v1_is_answered(harness, me):
    """Quien esperaba su turno para escribir en la del día no se queda sin respuesta."""
    client = await harness.connect(handshake={"token": me["token"]})
    conv = client.ready["conversation"]["id"]
    async with http(harness, me) as c:
        v1 = asyncio.create_task(c.post("/v1/chat/completions", headers={"x-fogar-conversation": conv},
                                        json={"messages": [{"role": "user", "content": "hold"}]}))
        await client.collect(lambda m: bool(of_type(m, "turn_start")))
        await client.send({"type": "send", "text": "luego"})
        await asyncio.sleep(0.1)
        assert await delete(harness, me, conv) == (204, None)
        await client.collect(lambda m: len(of_type(m, "turn_end")) == 2)
        assert (await v1).status_code >= 400
    assert_turns_paired(client.messages)
    assert "conversation_deleting" in json.dumps([m for m in client.messages if isinstance(m, dict)])


async def test_what_waited_for_permission_is_closed(harness, me):
    conv = await created(harness, me)
    approvals = harness.app.state.approvals
    fixture = Path(__file__).parents[2] / "fixtures/openclaw_approvals.json"
    asked = json.loads(fixture.read_text("utf-8"))["exec_requested"]
    asked["request"]["sessionKey"] = session_key_for("main", conv)
    asked["expiresAtMs"] = int(time.time() * 1000) + 60_000
    approvals.on_event("exec.approval.requested", asked)
    assert len(approvals.pending_for(conv)) == 1
    assert await delete(harness, me, conv) == (204, None)
    assert approvals.pending_for(conv) == []


async def test_an_abort_that_did_not_go_out_is_owed(harness, me, monkeypatch):
    """OpenClaw cae mientras se cierra: al volver restauraría lo que aquí ya salió como retirado."""
    conv = await created(harness, me)
    client = await harness.connect(handshake={"token": me["token"], "conversation": conv})
    await client.send({"type": "send", "text": "hold"})
    await client.collect(lambda m: bool(of_type(m, "turn_start")))
    aborted = []

    async def down(key, run_id):
        aborted.append(run_id)
        return False

    monkeypatch.setattr(harness.app.state.openclaw, "abort_run", down)
    assert await delete(harness, me, conv) == (204, None)
    (run_id,) = aborted  # y una sola vez
    assert harness.app.state.turn_registry.take_owed_abort(run_id) == session_key_for("main", conv)


@pytest.mark.parametrize("broken", ["audit", "drain"])
async def test_a_database_that_fails_never_reopens_a_marked_one(harness, me, db_engine, monkeypatch, broken):
    conv = await created(harness, me)
    state = harness.app.state
    real = state.conversations.set_deleting

    async def set_deleting(c, on):
        if not on:
            raise RuntimeError("disk")
        await real(c, on)

    async def record() -> None:
        if broken == "audit":
            raise RuntimeError("disk")

    with monkeypatch.context() as m:
        m.setattr(state.conversations, "set_deleting", set_deleting)
        if broken == "drain":
            m.setattr(deletion, "DRAIN_S", 0.05)
            m.setattr(state.openclaw, "writing", lambda key: True)
        c = await state.conversations.get(conv)
        if broken == "audit":
            with pytest.raises(RuntimeError):
                await state.conversation_deletion.delete(c, record)
        else:
            assert await state.conversation_deletion.delete(c, record) == deletion.UNCONFIRMED
    if broken == "audit":  # no llegó a marcarse: se sigue usando
        client = await harness.connect(handshake={"token": me["token"], "conversation": conv})
        assert of_type(await run_turn(client, "hola"), "turn_end")[0]["reason"] == "done"
    else:  # sigue marcada: nadie la usa hasta que se elimine
        assert c.session_key in state.conversations.index.sealed
        monkeypatch.setattr(deletion, "RESUME_DELAY_S", 0)
        await state.conversation_deletion.resume()  # sin reiniciar: al volver a conectar con OpenClaw
        assert await state.conversations.get(conv) is None


async def test_todays_one_is_never_found_closed(harness, me, db_engine, monkeypatch):
    """Quien no pide conversación llega justo al cerrarse la del día: ni 4100 ni error, a otra."""
    today = await harness.connect(handshake={"token": me["token"]})
    conv = today.ready["conversation"]["id"]
    await run_turn(today, "hola")
    await today.ws.close()
    state, arrived, loop = harness.app.state, [], asyncio.get_running_loop()
    seal = state.conversations.index.seal

    def sealing(key):  # en el loop del gateway: el cliente conecta en el de la prueba
        seal(key)
        arrived.append(asyncio.run_coroutine_threadsafe(
            harness.connect(handshake={"token": me["token"]}), loop))

    async def ask():
        async with http(harness, me) as c:
            return await c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hola"}]})

    drain = state.conversation_deletion._drain

    async def slow(key):
        await drain(key)
        client, answer = await asyncio.wrap_future(arrived[0]), await ask()
        assert client.ready["conversation"]["id"] != conv and answer.status_code == 200

    monkeypatch.setattr(state.conversations.index, "seal", sealing)
    monkeypatch.setattr(state.conversation_deletion, "_drain", slow)
    assert await delete(harness, me, conv) == (204, None)


@pytest.mark.parametrize("taken", [False, True])
async def test_a_refusal_gives_todays_one_its_day_back(harness, me, db_engine, taken):
    today = await harness.connect(handshake={"token": me["token"]})
    conv = today.ready["conversation"]["id"]
    await run_turn(today, "hola")
    if not taken:  # abierta, pasa a otra del día al cerrarse esta
        await today.ws.close()
        await until(lambda: not harness.app.state.client_registry.bridges())
    day = row(db_engine, conv).day
    harness.openclaw.delete_mode = "INVALID_REQUEST"
    assert (await delete(harness, me, conv))[0] == 502
    left = row(db_engine, conv)
    assert day is not None and (left.day, left.deleting_at) == (None if taken else day, None)


async def test_an_unfinished_one_ends_on_the_next_connection(harness, me, db_engine):
    conv = await created(harness, me)
    harness.openclaw.add_session(session_key_for("main", conv))
    harness.openclaw.delete_mode = "hang"
    assert (await delete(harness, me, conv))[0] == 503
    async with http(harness, me) as c:
        assert [x["deleting"] for x in (await c.get("/conversations")).json() if x["id"] == conv] == [True]
        assert (await c.get(f"/conversations/{conv}")).json()["deleting"] is True
        harness.openclaw.delete_mode = None
        told: list = []
        publish = harness.app.state.events.publish_conversation
        harness.app.state.events.publish_conversation = lambda *a: (told.append(a[0]), publish(*a))
        before = len(harness.openclaw.deletes)
        loop = harness.app.state.agent_setup_task.get_loop()  # el del gateway: su conexión es de ese hilo
        for _ in range(2):  # dos conexiones seguidas: un solo borrado
            loop.call_soon_threadsafe(harness.app.state.openclaw.on_connected)
        await until(lambda: row(db_engine, conv) is None)
        await until(lambda: told == ["conversation_deleted"])
        assert len(harness.openclaw.deletes) == before + 1
        assert (await c.get(f"/conversations/{conv}")).status_code == 404
    with Session(db_engine) as s:  # solo la de quien lo pidió
        assert len(s.exec(select(AuditEventRecord).where(
            AuditEventRecord.action == "conversations.delete", AuditEventRecord.effect == "allow",
        )).all()) == 1


async def test_a_title_that_never_answered_still_counts(harness, me, monkeypatch):
    """Vence su espera, pero OpenClaw aún puede escribirlo: borrar ahora la volvería a crear."""
    monkeypatch.setattr(deletion, "DRAIN_S", 0.1)
    conv = await created(harness, me)
    key, openclaw = session_key_for("main", conv), harness.app.state.openclaw
    answer: asyncio.Future = asyncio.get_running_loop().create_future()
    real = openclaw._client.request

    async def request(method, params, timeout=10.0):
        if method != "sessions.patch":
            return await real(method, params, timeout)
        try:
            return await asyncio.wait_for(answer, timeout)
        except TimeoutError:
            raise OrchestratorRequestError("orchestrator_unavailable", timed_out=True) from None

    monkeypatch.setattr(openclaw._client, "request", request)
    with pytest.raises(OrchestratorRequestError) as late:
        await openclaw.request("sessions.patch", {"key": key, "autoLabel": "x"}, 0.05)
    assert late.value.timed_out and openclaw.writing(key)
    assert await delete(harness, me, conv) == (503, "orchestrator_unavailable")
    answer.set_result({})
    assert await delete(harness, me, conv) == (204, None)


async def test_no_channel_for_a_closed_one(harness, me):
    conv = await created(harness, me)
    state = harness.app.state
    conversation = await state.conversations.get(conv)
    state.conversations.index.seal(conversation.session_key)
    with pytest.raises(OrchestratorError, match="conversation_deleting"):
        state.channel_hub.get_or_create(conversation)
    assert state.channel_hub.get(conversation.session_key) is None
