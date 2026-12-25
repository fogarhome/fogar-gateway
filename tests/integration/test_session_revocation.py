"""G-06 (#218): revocar un cliente corta sus sesiones vivas (4200 «credential revoked»), contra un
uvicorn real con la app completa (lifespan incluido) y un cliente `websockets` real."""

import asyncio
import json
import threading
import time

import httpx
import pytest
import uvicorn
import websockets
from sqlmodel import Session

from fogar_gateway.core.config import settings
from fogar_gateway.db.models import ClientRecord
from fogar_gateway.main import app
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.stats import gateway_stats
from tests.integration.conftest import (
    ADMIN_TOKEN,
    CLIENT_ID,
    VALID_KEY,
    _configure_app_mocks,
)

HANDSHAKE = {"token": VALID_KEY, "protocol": 5, "input_mode": "text", "output_mode": ["text"]}
INTERVAL_S = 0.2
# La puerta de salida de la issue es ≤ 15 s; con intervalos cortos debe cerrar mucho antes.
CLOSE_DEADLINE_S = 5.0


@pytest.fixture
def server(seed_client, mock_registry, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", INTERVAL_S)
    _configure_app_mocks(mock_registry, monkeypatch)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="warning", loop="asyncio", lifespan="on"
    )
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn no arrancó")
        time.sleep(0.01)
    yield srv.servers[0].sockets[0].getsockname()[1]
    srv.should_exit = True
    thread.join(timeout=15)


async def _open(port):
    ws = await websockets.connect(f"ws://127.0.0.1:{port}/ws/stream")
    await ws.send(json.dumps(HANDSHAKE))
    ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
    assert ready["type"] == "ready"
    return ws


async def _expect_revoked(ws):
    started = time.monotonic()
    with pytest.raises(websockets.ConnectionClosed) as exc:
        while True:
            await asyncio.wait_for(ws.recv(), timeout=CLOSE_DEADLINE_S)
    elapsed = time.monotonic() - started
    close = exc.value.rcvd
    assert close is not None
    assert (close.code, close.reason) == (4200, "credential revoked")
    assert elapsed < CLOSE_DEADLINE_S
    return elapsed


def _admin(port):
    return httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", headers={"x-admin-token": ADMIN_TOKEN}
    )


async def _session_status():
    sessions = app.state.session_registry.get_all()
    assert len(sessions) == 1
    return sessions[0].status


@pytest.mark.parametrize("revocation", ["delete", "deactivate", "rotate"])
async def test_revoking_a_client_closes_its_live_session(server, revocation):
    ws = await _open(server)
    async with _admin(server) as admin:
        if revocation == "delete":
            r = await admin.delete(f"/home/devices/{CLIENT_ID}")
            assert r.status_code == 204
        elif revocation == "deactivate":
            r = await admin.patch(f"/home/devices/{CLIENT_ID}", json={"is_active": False})
            assert r.status_code == 200
        else:
            r = await admin.post(f"/home/devices/{CLIENT_ID}/rotate-key")
            assert r.status_code == 200

    await _expect_revoked(ws)
    await asyncio.sleep(0.2)  # deja terminar el teardown del lado del servidor
    assert await _session_status() == "revoked"
    assert app.state.client_registry.get(CLIENT_ID) is None


async def test_out_of_band_db_deactivation_revokes_within_one_interval(server, db_engine):
    """#265: sin caché, desactivar escribiendo en la BD desde fuera del proceso del gateway
    corta la sesión en la siguiente revalidación, ≤ SESSION_REVALIDATE_INTERVAL_S (+ margen)."""
    ws = await _open(server)
    with Session(db_engine) as s:
        rec = s.get(ClientRecord, CLIENT_ID)
        rec.is_active = False
        s.add(rec)
        s.commit()
    elapsed = await _expect_revoked(ws)
    assert elapsed < INTERVAL_S + 0.5


async def test_transient_db_error_does_not_close_the_session(server, monkeypatch):
    calls = {"n": 0, "failed": 0}
    real = db_client.revalidate

    async def flaky(key_hash):
        calls["n"] += 1
        if calls["n"] in (1, 2):
            calls["failed"] += 1
            raise RuntimeError("database is locked")
        return await real(key_hash)

    monkeypatch.setattr(db_client, "revalidate", flaky)
    ws = await _open(server)
    await asyncio.sleep(INTERVAL_S * 8)  # varias revalidaciones, las 2 primeras fallan
    assert calls["failed"] == 2 and calls["n"] > 2
    assert ws.close_code is None  # sigue abierta

    async with _admin(server) as admin:  # y una revocación posterior sí la corta
        assert (await admin.delete(f"/home/devices/{CLIENT_ID}")).status_code == 204
    await _expect_revoked(ws)


async def test_healthy_session_stays_open(server):
    ws = await _open(server)
    await asyncio.sleep(INTERVAL_S * 6)
    assert ws.close_code is None
    await ws.close()


def test_defaults():
    from fogar_gateway.core.config import Settings

    assert Settings.model_fields["SESSION_REVALIDATE_INTERVAL_S"].default == 10.0
    assert "SESSION_CACHE_TTL_S" not in Settings.model_fields


async def test_client_recreated_with_same_key_but_new_id_revokes_the_session(server, db_engine):
    """La MISMA clave pasa a otro cliente (otro id) dentro de la ventana: es otro cliente, la
    sesión del anterior debe cerrarse. (El anterior ya no se borra, M20: se le cambia la clave.)"""
    ws = await _open(server)
    with Session(db_engine) as s:
        old = s.get(ClientRecord, CLIENT_ID)
        old.key_hash = hash_key("otra-clave")
        s.add(old)
        s.commit()
        s.add(ClientRecord(id="otro-id", name="Nuevo", key_hash=hash_key(VALID_KEY), is_active=True))
        s.commit()
    await _expect_revoked(ws)


@pytest.mark.parametrize("allowed", [["a"], []])
async def test_narrowing_allowed_agents_closes_the_live_session_with_4020(server, allowed):
    """C-r6-1: quitar el agente de la sesión de `allowed_agents` la corta (4020, no 4200: la
    clave sigue valiendo); ampliarlo o mantenerlo (en otras mayúsculas) no la toca."""
    ws = await _open(server)
    async with _admin(server) as admin:
        r = await admin.patch(f"/home/devices/{CLIENT_ID}", json={"allowed_agents": ["MAIN", "a"]})
        assert r.status_code == 200, r.text
        await asyncio.sleep(INTERVAL_S * 3)
        assert ws.close_code is None
        r = await admin.patch(f"/home/devices/{CLIENT_ID}", json={"allowed_agents": allowed})
        assert r.status_code == 200, r.text
    with pytest.raises(websockets.ConnectionClosed) as exc:
        while True:
            await asyncio.wait_for(ws.recv(), timeout=CLOSE_DEADLINE_S)
    assert exc.value.rcvd is not None
    assert (exc.value.rcvd.code, exc.value.rcvd.reason) == (4020, "agent not permitted")
    await asyncio.sleep(0.2)  # deja terminar el teardown del lado del servidor
    # Distinto de una clave revocada en /system/sessions (evento) y en las estadísticas.
    [record] = app.state.session_registry.get_all()
    assert "agent_revoked" in [e.stage for e in record.events]
    assert "session_revoked" not in [e.stage for e in record.events]
    assert gateway_stats.snapshot()["sessions_closed"] == {"agent_revoked": 1}


async def test_losing_write_closes_the_session_with_4011(server):
    """#410: quitarle `conversations:write` a un aparato con la sesión abierta la cierra con 4011
    (no 4200: su clave sigue valiendo) en la siguiente revalidación."""
    ws = await _open(server)
    async with _admin(server) as admin:
        r = await admin.patch(f"/home/devices/{CLIENT_ID}", json={"scopes": ["conversations:read"]})
        assert r.status_code == 200, r.text
    with pytest.raises(websockets.ConnectionClosed) as exc:
        while True:
            await asyncio.wait_for(ws.recv(), timeout=CLOSE_DEADLINE_S)
    assert exc.value.rcvd is not None
    assert (exc.value.rcvd.code, exc.value.rcvd.reason) == (4011, "missing scope")


async def test_taking_an_agent_from_a_person_closes_their_live_session(server, db_engine):
    """Quitarle un agente a una persona corta la sesión que tiene abierta con él, sin que vuelva a
    entrar; su aparato no se toca."""
    from fogar_gateway.db.models import MembershipRecord, UserRecord

    with Session(db_engine) as s:
        s.add(UserRecord(id="ana", username="ana", display_name="Ana", password_hash="h"))
        s.commit()
        s.add(MembershipRecord(user_id="ana", home_id="home", role="member"))
        device = s.get(ClientRecord, CLIENT_ID)
        device.user_id = "ana"
        s.add(device)
        s.commit()
    ws = await _open(server)
    async with _admin(server) as admin:
        r = await admin.patch("/home/users/ana", json={"allowed_agents": ["a"], "agent": "a"})
        assert r.status_code == 200, r.text
    with pytest.raises(websockets.ConnectionClosed) as exc:
        while True:
            await asyncio.wait_for(ws.recv(), timeout=CLOSE_DEADLINE_S)
    assert exc.value.rcvd is not None and exc.value.rcvd.code == 4020


async def test_losing_the_house_cuts_a_live_household_conversation(server, db_engine):
    """Con un rol que ya no controla la casa no se habla en una conversación del hogar: la sesión que
    ya estaba dentro se cierra con 4011, sin volver a entrar."""
    from fogar_gateway.db.models import ConversationRecord, MembershipRecord, UserRecord

    with Session(db_engine) as s:
        s.add(UserRecord(id="ana", username="ana", display_name="Ana", password_hash="h"))
        s.commit()
        s.add(MembershipRecord(user_id="ana", home_id="home", role="member"))
        s.add(ConversationRecord(id="comun", client_id=CLIENT_ID, home_id="home", agent="main",
                                 session_key="agent:main:fogar-comun", kind="created"))
        s.commit()
        device = s.get(ClientRecord, CLIENT_ID)
        device.user_id = "ana"
        s.add(device)
        s.commit()
    async with _admin(server) as admin:
        role = await admin.post("/home/roles", json={
            "name": "Dev", "permissions": ["chat", "house.view", "house.control"]})
        rid = role.json()["id"]
        assert (await admin.patch("/home/users/ana", json={"role_id": rid})).status_code == 200
        ws = await websockets.connect(f"ws://127.0.0.1:{server}/ws/stream")
        await ws.send(json.dumps({**HANDSHAKE, "conversation": "comun"}))
        assert json.loads(await asyncio.wait_for(ws.recv(), timeout=5))["type"] == "ready"
        await asyncio.sleep(INTERVAL_S * 2)  # con el rol entero, la revalidación no la corta
        r = await admin.patch(f"/home/roles/{rid}", json={"permissions": ["chat"]})
        assert r.status_code == 200, r.text
    with pytest.raises(websockets.ConnectionClosed) as exc:
        while True:
            await asyncio.wait_for(ws.recv(), timeout=CLOSE_DEADLINE_S)
    assert exc.value.rcvd is not None
    assert (exc.value.rcvd.code, exc.value.rcvd.reason) == (4011, "missing scope")
