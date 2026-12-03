"""`/home/ha` (#462, I2): la copia de la casa de HA, solo lectura, y su stream SSE."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from fogar_gateway.api import ha_home_routes
from fogar_gateway.api.deps import Machine
from fogar_gateway.services import events as ev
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
    monkeypatch.setattr(ev, "STREAM_MAX_S", 0.1)
    await _open_ready(home)
    resp = await ha_home_routes.get_stream(_request(home), Machine())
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
    monkeypatch.setattr(ev, "STREAM_MAX_S", 0.05)
    resp = await ha_home_routes.get_stream(_request(home), Machine())
    events = _events([c async for c in resp.body_iterator])
    assert [e["type"] for e in events] == ["status"]
    assert events[0]["status"] == "disconnected"


async def test_stream_forwards_state(home, monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 0.5)
    fake = await _open_ready(home)
    resp = await ha_home_routes.get_stream(_request(home), Machine())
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
        out.append(listener.queue.get_nowait())
    return out


async def test_stream_reports_disconnect(home, monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 0.5)
    fake = await _open_ready(home)
    resp = await ha_home_routes.get_stream(_request(home), Machine())
    stream = resp.body_iterator
    for _ in range(3):
        await anext(stream)
    home.tunnel_closed(fake.owner, "unavailable")
    event = _events([await asyncio.wait_for(anext(stream), 1.0)])[0]
    assert event["type"] == "status" and event["status"] == "disconnected"
    await stream.aclose()


async def test_stream_closes_when_the_listener_overflows(home, monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 5.0)
    resp = await ha_home_routes.get_stream(_request(home), Machine())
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
