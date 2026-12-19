"""Tests for GET /healthz and GET /ready."""

from unittest.mock import AsyncMock

import httpx
import pytest

from fogar_gateway.core.config import settings


def test_healthz_always_200(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_ready_all_ok(client):
    r = client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["services"]["orchestrator"] == "ok"
    assert body["services"]["transcriber"] == "ok"
    assert body["services"]["tts"] == "ok"


def test_ready_orchestrator_down_returns_503(client, mock_orchestrator):
    mock_orchestrator.ping = AsyncMock(return_value=False)
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "unavailable"
    assert r.json()["services"]["orchestrator"] == "unavailable"


def test_ready_tts_down_returns_200_degraded(client, mock_services):
    mock_services.get("http://localhost:8005/ready").mock(side_effect=httpx.ConnectError("down"))
    r = client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "degraded"
    assert body["services"]["tts"] == "unavailable"
    assert body["services"]["orchestrator"] == "ok"


def test_ready_transcriber_down_returns_200_degraded(client, mock_services):
    mock_services.get(f"http://{settings.TRANSCRIBER_WS_URL}/ready").mock(
        side_effect=httpx.ConnectError("down")
    )
    r = client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "degraded"
    assert body["services"]["transcriber"] == "unavailable"


def test_ready_is_cached_for_a_few_seconds(client, mock_services, mock_orchestrator, monkeypatch):
    """#338: a public GET must not probe the services every time; it does again after the TTL."""
    from fogar_gateway.api import health_routes

    mock_orchestrator.ping = AsyncMock(return_value=True)
    probe = mock_services.get("http://localhost:8005/ready")
    first = client.get("/ready")
    second = client.get("/ready")
    assert second.json() == first.json()
    assert mock_orchestrator.ping.await_count == 1
    assert probe.call_count == 1

    monkeypatch.setattr(health_routes, "READY_TTL_S", 0.0)
    client.get("/ready")
    assert mock_orchestrator.ping.await_count == 2
    assert probe.call_count == 2


def test_ready_cache_keeps_the_503(client, mock_orchestrator):
    mock_orchestrator.ping = AsyncMock(return_value=False)
    assert client.get("/ready").status_code == 503
    assert client.get("/ready").status_code == 503
    assert mock_orchestrator.ping.await_count == 1


def test_concurrent_ready_requests_share_one_probe(client, mock_orchestrator):
    """#338: with a slow outage every GET that arrives while the probe runs must wait for it,
    not start its own."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    calls = 0

    async def slow_ping():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.5)
        return False

    mock_orchestrator.ping = slow_ping
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: client.get("/ready"), range(3)))
    assert [r.status_code for r in responses] == [503, 503, 503]
    assert calls == 1


def test_lifespan_runs_migrations(client, _skip_lifespan_migrations):
    # The fixture stubs run_migrations out; this pins that startup still calls it.
    assert _skip_lifespan_migrations == [None]


# --- voz `off`: un proveedor desactivado a propósito no degrada /ready ----------------------


@pytest.fixture
def stt_off(monkeypatch):
    """Antes que `client`, que construye los proveedores al arrancar."""
    monkeypatch.setattr(settings, "STT_PROVIDER", "off")


@pytest.fixture
def tts_off(monkeypatch):
    monkeypatch.setattr(settings, "TTS_PROVIDER", "off")


def test_ready_voice_off_is_ok_not_degraded(stt_off, tts_off, client):
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "services": {
        "orchestrator": "ok", "transcriber": "unavailable", "tts": "unavailable"}}


def test_ready_stt_off_and_tts_down_is_degraded(stt_off, client, mock_services):
    mock_services.get("http://localhost:8005/ready").mock(side_effect=httpx.ConnectError("down"))
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json()["status"] == "degraded"
    assert r.json()["services"]["tts"] == "unavailable"


def test_ready_voice_off_and_orchestrator_down_is_503(stt_off, tts_off, client,
                                                       mock_orchestrator):
    mock_orchestrator.ping = AsyncMock(return_value=False)
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "unavailable"
