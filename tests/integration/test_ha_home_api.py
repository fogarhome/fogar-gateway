"""`/home/ha` (#462, I2): la copia de la casa de HA, solo lectura, y su stream SSE."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from fogar_gateway.api import ha_home_routes
from fogar_gateway.api.deps import Caller, Machine
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.ha import home as home_mod
from fogar_gateway.services.ha.home import HomeAssistantHome
from tests.fakes.fake_ha import FakeHa
from tests.integration.conftest import ADMIN_TOKEN


async def _until(cond, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("condition not met")
        await asyncio.sleep(0.001)


async def _open_ready(home: HomeAssistantHome) -> FakeHa:
    fake = FakeHa(home)
    fake.open()
    await _until(lambda: home.status == "ready")
    return fake


@pytest.fixture
def portal_home(client):
    """La copia de la app, que vive en el bucle del TestClient."""
    from fogar_gateway.main import app

    def run(coro_fn):
        return client.portal.call(coro_fn)

    return app.state.ha_home, run


def test_summary_without_bridge(client, admin_headers):
    r = client.get("/home/ha", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "disconnected"
    assert body["synced_at"] is None
    assert body["counts"] == {"floors": 0, "areas": 0, "devices": 0, "entities": 0}


def test_home_503_when_not_ready(client, admin_headers):
    r = client.get("/home/ha/home", headers=admin_headers)
    assert r.status_code == 503
    assert r.json() == {"detail": {"code": "ha_unavailable", "status": "disconnected"}}


def test_home_ready_returns_snapshot(client, admin_headers, portal_home):
    home, run = portal_home

    async def go():
        await _open_ready(home)

    run(go)
    r = client.get("/home/ha/home", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert {e["entity_id"] for e in body["entities"]} >= {"light.lampara"}
    assert body["areas"] and body["floors"] and "as_of" in body
    assert client.get("/home/ha", headers=admin_headers).json()["status"] == "ready"


def test_requires_home_read(client, ha_bearer_headers):
    # El aparato de prueba solo tiene `conversations:write`.
    for path in ("/home/ha", "/home/ha/home", "/home/ha/stream"):
        r = client.get(path, headers=ha_bearer_headers)
        assert r.status_code == 403, path
        assert "missing_scope" in json.dumps(r.json())
    assert client.get("/home/ha").status_code == 401
    assert client.get("/home/ha", headers={"x-admin-token": ADMIN_TOKEN}).status_code == 200


def test_home_readable_with_control_only(client, admin_headers, ha_bearer_headers):
    r = client.post("/home/devices", json={"name": "Panel", "scopes": ["conversations:write", "home:control"]},
                    headers=admin_headers)
    assert r.status_code == 201
    control = {"authorization": f"Bearer {r.json()['client_key']}"}
    assert client.get("/home/ha", headers=control).status_code == 200
    r = client.get("/home/ha", headers=ha_bearer_headers)  # solo conversations:write
    assert r.status_code == 403 and "missing_scope" in json.dumps(r.json())


def test_home_without_admin_only_shows_exposed_entities(client, admin_headers, portal_home):
    home, run = portal_home

    async def go():
        await _open_ready(home)

    run(go)
    r = client.post("/home/devices", json={"name": "Panel", "scopes": ["conversations:write", "home:control"]},
                    headers=admin_headers)
    limited = {"authorization": f"Bearer {r.json()['client_key']}"}
    everything = {e["entity_id"] for e in client.get("/home/ha/home", headers=admin_headers).json()["entities"]}
    seen = {e["entity_id"] for e in client.get("/home/ha/home", headers=limited).json()["entities"]}
    assert seen == {"light.lampara"} and everything > seen


def test_prefix_is_not_swallowed_by_the_web(client):
    # Sin credencial: 401 del router, no un 404 ni el index del panel.
    assert client.get("/home/ha/nope").status_code in (401, 404)


# Stream: la función de la ruta, con una copia propia y una petición falsa.


def _request(home: HomeAssistantHome):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ha_home=home)))


def _events(chunks: list[str]) -> list[dict]:
    out = []
    for c in chunks:
        text = c if isinstance(c, str) else c.decode()
        for line in text.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[len("data: ") :]))
    return out


@pytest.fixture
async def home():
    h = HomeAssistantHome()
    yield h
    await h.aclose()


async def test_stream_starts_with_status_and_snapshot(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.1)
    await _open_ready(home)
    resp = await ha_home_routes.get_stream(_request(home), Machine(), None)
    assert resp.media_type == "text/event-stream"
    assert resp.headers["cache-control"] == "no-cache"
    chunks = [c async for c in resp.body_iterator]
    assert chunks[0] == "retry: 1000\n\n"
    events = _events(chunks)
    assert [e["type"] for e in events[:2]] == ["status", "snapshot"]
    assert events[0]["status"] == "ready"
    assert any(e["entity_id"] == "light.lampara" for e in events[1]["entities"])
    assert home._listeners == set()


async def test_stream_without_copy_sends_only_status(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)
    resp = await ha_home_routes.get_stream(_request(home), Machine(), None)
    events = _events([c async for c in resp.body_iterator])
    assert [e["type"] for e in events] == ["status"]
    assert events[0]["status"] == "disconnected"


async def test_stream_forwards_state(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.5)
    fake = await _open_ready(home)
    resp = await ha_home_routes.get_stream(_request(home), Machine(), None)
    stream = resp.body_iterator
    await anext(stream)  # retry
    await anext(stream)  # status
    await anext(stream)  # snapshot
    fake.emit_state(
        "light.lampara",
        {
            "state": "off",
            "attributes": {},
            "last_changed": "2026-11-30T12:00:00+00:00",
            "last_updated": "2026-11-30T12:00:00+00:00",
        },
    )
    event = _events([await asyncio.wait_for(anext(stream), 1.0)])[0]
    assert event["type"] == "state" and event["entity_id"] == "light.lampara"
    await stream.aclose()
    assert home._listeners == set()


async def test_exposed_only_listener_skips_unexposed_entities(home):
    fake = await _open_ready(home)
    state = {"state": "off", "attributes": {}, "last_changed": "2026-11-30T12:00:00+00:00",
             "last_updated": "2026-11-30T12:00:00+00:00"}
    limited, full = home.listen(exposed_only=True), home.listen()
    fake.emit_state("sensor.temperatura", state)  # no expuesta
    fake.emit_state("light.lampara", state)
    assert [e["entity_id"] for e in _drain(limited)] == ["light.lampara"]
    assert [e["entity_id"] for e in _drain(full)] == ["sensor.temperatura", "light.lampara"]
    # Un aparato cuyas entidades no se ven tampoco se ve (ni su nombre, fabricante o modelo).
    home._copy.devices["dev2"] = {"id": "dev2", "name": "Secreto"}
    home._copy.entities["sensor.temperatura"]["device_id"] = "dev2"
    home._emit_snapshot()
    [snap] = _drain(limited)
    assert {e["entity_id"] for e in snap["entities"]} == {"light.lampara"}
    assert [d["id"] for d in snap["devices"]] == ["dev1"]
    assert {d["id"] for d in home.snapshot()["devices"]} == {"dev1", "dev2"}
    assert [d["id"] for d in home.snapshot(exposed_only=True)["devices"]] == ["dev1"]


def _drain(listener) -> list[dict]:
    out = []
    while not listener.queue.empty():
        out.append(listener.queue.get_nowait()[1])
    return out


async def test_stream_reports_disconnect(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.5)
    fake = await _open_ready(home)
    resp = await ha_home_routes.get_stream(_request(home), Machine(), None)
    stream = resp.body_iterator
    for _ in range(3):
        await anext(stream)
    home.tunnel_closed(fake.owner, "unavailable")
    event = _events([await asyncio.wait_for(anext(stream), 1.0)])[0]
    assert event["type"] == "status" and event["status"] == "disconnected"
    await stream.aclose()


async def test_stream_closes_when_the_listener_overflows(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 5.0)
    resp = await ha_home_routes.get_stream(_request(home), Machine(), None)
    stream = resp.body_iterator
    await anext(stream)
    await anext(stream)
    (listener,) = home._listeners
    listener.overflowed = True
    chunks = await asyncio.wait_for(_collect(stream), 1.0)
    assert chunks == []
    assert home._listeners == set()


async def _collect(stream) -> list:
    return [c async for c in stream]


# Reanudar con `Last-Event-ID`: solo lo perdido; si no se puede, la foto entera.


def _ids_and_events(chunks: list[str]) -> list[tuple[int | None, dict]]:
    out = []
    for c in chunks:
        event_id = None
        for line in c.splitlines():
            if line.startswith("id: "):
                event_id = int(line[len("id: ") :])
            elif line.startswith("data: "):
                out.append((event_id, json.loads(line[len("data: ") :])))
    return out


def _state(value: str, minute: int) -> dict:
    ts = f"2026-11-30T12:{minute:02d}:00+00:00"
    return {"state": value, "attributes": {}, "last_changed": ts, "last_updated": ts}


async def _open(home: HomeAssistantHome, last_id: int | None, principal=None) -> list:
    resp = await ha_home_routes.get_stream(
        _request(home), principal or Machine(), None if last_id is None else str(last_id)
    )
    return _ids_and_events([c async for c in resp.body_iterator])


async def test_resume_sends_only_what_was_missed(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)
    fake = await _open_ready(home)
    first = await _open(home, None)
    assert [e["type"] for _, e in first] == ["status", "snapshot"]
    assert first[0][0] is None  # `status` no es un punto de reanudación
    snap_id = first[1][0]
    assert snap_id == home.last_id
    fake.emit_state("light.lampara", _state("off", 1))
    fake.emit_state("sensor.temperatura", _state("21", 2))
    again = await _open(home, snap_id)
    assert [e["type"] for _, e in again] == ["status", "state", "state"]
    assert [e["entity_id"] for _, e in again[1:]] == ["light.lampara", "sensor.temperatura"]
    assert [i for i, _ in again[1:]] == [snap_id + 1, snap_id + 2]
    # Al día: solo `status`; y quien solo ve lo expuesto no recibe la entidad no expuesta.
    assert [e["type"] for _, e in await _open(home, home.last_id)] == ["status"]
    limited = home.listen(exposed_only=True)
    assert [e["entity_id"] for _, e in home.replay(limited, snap_id)] == ["light.lampara"]
    limited.close()


async def test_resume_falls_back_to_the_whole_copy(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)
    fake = await _open_ready(home)
    before = home.last_id
    home._emit_snapshot()  # una lista cambió: lo de antes ya no se puede reenviar
    after = home.last_id
    for last_id in (before, after + 1, before - 10**9, "basura"):
        events = await _open(home, last_id)
        assert [e["type"] for _, e in events] == ["status", "snapshot"], last_id
        assert events[1][0] == home.last_id
    # El historial es acotado: lo que se salió obliga a la foto; lo reciente se reanuda.
    for i in range(home_mod.HISTORY_MAX + 5):
        fake.emit_state("light.lampara", _state(str(i), i % 60))
    assert [e["type"] for _, e in await _open(home, after)] == ["status", "snapshot"]
    recent = home.last_id - 3
    assert [e["type"] for _, e in await _open(home, recent)] == ["status", "state", "state", "state"]


@pytest.mark.parametrize("gone", ["tunnel_closed", "bridge_detached"])
async def test_what_was_kept_for_resuming_goes_with_the_copy(home, monkeypatch, gone):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)
    fake = await _open_ready(home)
    last = home.last_id
    fake.emit_state("light.lampara", _state("off", 1))
    if gone == "tunnel_closed":
        home.tunnel_closed(fake.owner, "unavailable")
    else:
        home.bridge_detached(fake.owner)
    # Sin copia no queda nada de HA que reenviar: solo el estado de ahora.
    assert [e["type"] for _, e in await _open(home, last)] == ["status"]
    listener = home.listen()
    assert home.replay(listener, last) is None
    listener.close()


async def test_a_cut_device_gets_the_whole_copy(home, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)

    async def same(*_):
        return True

    monkeypatch.setattr(ha_home_routes, "_same_view", same)
    await _open_ready(home)
    tele = Caller(Client(id="tele", key_hash="h", is_active=True, scopes=frozenset({"home:read"})))
    last = home.last_id
    assert [e["type"] for _, e in await _open(home, last, tele)] == ["status"]
    home.close_client("tele")  # sus permisos cambiaron mientras no estaba conectado
    assert [e["type"] for _, e in await _open(home, last, tele)] == ["status", "snapshot"]
    other = Caller(Client(id="movil", key_hash="h2", is_active=True, scopes=frozenset({"home:read"})))
    assert [e["type"] for _, e in await _open(home, last, other)] == ["status"]


async def test_a_view_that_changed_before_listening_ends_the_stream(home, monkeypatch):
    async def changed(*_):
        return False

    monkeypatch.setattr(ha_home_routes, "_same_view", changed)
    await _open_ready(home)
    tele = Caller(Client(id="tele", key_hash="h", is_active=True, scopes=frozenset({"home:read"})))
    resp = await ha_home_routes.get_stream(_request(home), tele, None)
    assert [c async for c in resp.body_iterator] == ["retry: 1000\n\n"]  # reconecta con lo de ahora
    assert home._listeners == set()


async def test_controls_changed_reaches_everyone_and_is_replayed(home):
    await _open_ready(home)
    last = home.last_id
    limited, full = home.listen(exposed_only=True), home.listen()
    home.controls_changed()
    assert _drain(limited) == _drain(full) == [{"type": "controls"}]
    assert [e for _, e in home.replay(limited, last)] == [{"type": "controls"}]
    limited.close()
    full.close()


async def test_what_a_state_event_cannot_carry_comes_as_a_snapshot(home, monkeypatch):
    """Without the snapshot of every 25 s nothing else would fix the panel's copy: an entity that
    disappears and comes back (an integration reloaded), a new one with no registry entry and a new
    `friendly_name` come as one debounced snapshot. The panel's copy, applied as `lib/casa.ts` does
    (a `state` of an unknown entity is dropped), ends equal to `GET /home/ha/home`."""
    monkeypatch.setattr(home_mod, "REGISTRY_DEBOUNCE_S", 0.05)
    fake = await _open_ready(home)
    panel = {e["entity_id"]: e for e in home.snapshot()["entities"]}
    listener = home.listen()

    def apply() -> int:
        snapshots = 0
        for event in _drain(listener):
            if event["type"] == "snapshot":
                snapshots += 1
                panel.clear()
                panel.update({e["entity_id"]: e for e in event["entities"]})
            elif event["type"] == "state" and event["entity_id"] in panel:
                if event.get("removed"):
                    del panel[event["entity_id"]]
                else:
                    panel[event["entity_id"]] = {**panel[event["entity_id"]], **{
                        k: event[k] for k in ("state", "last_changed", "attributes")}}
        return snapshots

    fake.emit_state("light.lampara", None)  # integration reloaded: gone…
    fake.emit_state("light.lampara", {**_state("on", 1), "attributes": {"friendly_name": "Lámpara amigable"}})
    fake.emit_state("sensor.solo_estado", _state("3", 2))  # no registry entry
    fake.emit_state("light.lampara", {**_state("on", 3), "attributes": {"friendly_name": "Lámpara nueva"}})
    fake.emit_state("sensor.temperatura", _state("22", 4))  # a plain change: no snapshot for it
    await asyncio.sleep(0.3)
    assert apply() == 1  # one for the whole burst
    assert panel == {e["entity_id"]: e for e in home.snapshot()["entities"]}
    assert panel["light.lampara"]["name"] == "Lámpara nueva" and "sensor.solo_estado" in panel
    fake.emit_state("sensor.temperatura", _state("23", 5))
    await asyncio.sleep(0.2)
    assert apply() == 0
    listener.close()
