"""`OpenClawClient.request`: qué métodos deja llamar (#480) y el código de OpenClaw que expone."""

import asyncio
import json
import logging
import re

import pytest

from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.openclaw.client import (
    GROUP_METHODS,
    PLUGIN_METHODS,
    READ_METHODS,
    OpenClawClient,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.registry import TurnRegistry


def _client() -> OpenClawClient:
    turns = TurnRegistry()
    return OpenClawClient("127.0.0.1", 1, "tok", turns, FrameDispatcher(turns, ChannelHub()))


class _FakeWs:
    """Contesta cada petición con `reply` a través de la recogida por id del cliente."""

    def __init__(self, client: OpenClawClient, reply: dict) -> None:
        self._client = client
        self._reply = reply
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        self.sent.append(frame)
        fut = self._client._health_futures[frame["id"]]
        asyncio.get_running_loop().call_soon(fut.set_result, dict(self._reply))


async def test_request_allows_plugin_methods_only():
    assert {"fogar.hello", "fogar.catalog", "fogar.nextCall", "fogar.result"} == PLUGIN_METHODS
    assert not PLUGIN_METHODS & READ_METHODS
    client = _client()
    for method in ("chat.send", "chat.abort", "sessions.reset", "config.patch", "fogar.other"):
        with pytest.raises(ValueError):
            await client.request(method, {})
    # Sin conexión no sale, pero el método se acepta: un código estable, no ValueError.
    with pytest.raises(OrchestratorRequestError) as exc:
        await client.request("fogar.nextCall", {"waitMs": 55000})
    assert str(exc.value) == "orchestrator_unavailable"
    assert exc.value.upstream_code is None


async def test_sessions_patch_only_ever_carries_the_group_the_auto_title_or_a_restore():
    """`sessions.patch` also changes the model, archive and admin fields: only the group
    (`category`), the automatic title (`autoLabel`) and restoring an archived session go, and
    never two at once (#451, C4)."""
    assert "sessions.groups.put" not in GROUP_METHODS  # replaces the whole catalog: never
    client = _client()
    for params in ({"key": "k", "category": "x", "model": "m"}, {"key": "k", "archived": True},
                   {"key": "k"}, {"category": "x"}, {"key": "k", "category": None, "label": "y"},
                   {"key": "k", "autoLabel": "t", "model": "m"}, {"key": "k", "label": "t"},
                   {"key": "k", "displayName": "t"}, {"key": "k", "autoLabel": "t", "category": "x"},
                   {"autoLabel": "t"}, {"key": "k", "archived": False},
                   {"key": "k", "archived": True, "expectedSessionId": "s"},
                   {"key": "k", "archived": None, "expectedSessionId": "s"},
                   {"key": "k", "archived": 0, "expectedSessionId": "s"},
                   {"key": "k", "expectedSessionId": "s"},
                   {"key": "k", "archived": False, "expectedSessionId": "s", "model": "m"}):
        with pytest.raises(ValueError):
            await client.request("sessions.patch", params)
    for params in ({"key": "k", "category": None}, {"key": "k", "autoLabel": "Title"},
                   {"key": "k", "archived": False, "expectedSessionId": "s"}):
        with pytest.raises(OrchestratorRequestError):  # allowed: only the missing connection stops it
            await client.request("sessions.patch", params)


async def test_sessions_delete_only_ever_purges_one_known_session():
    """Without `purge` OpenClaw keeps a copy; without the id it could be another session."""
    client, ok = _client(), {"key": "k", "purge": True, "expectedSessionId": "s"}
    for params in ({}, {"key": "k"}, {"key": "k", "purge": True}, {**ok, "purge": 1}, {**ok, "purge": False},
                   {**ok, "expectedSessionId": ""}, {**ok, "expectedSessionId": None}, {**ok, "key": ""},
                   {**ok, "deleteTranscript": True}, {"key": "k", "expectedSessionId": "s"}):
        with pytest.raises(ValueError):
            await client.request("sessions.delete", params)
    with pytest.raises(OrchestratorRequestError) as exc:  # allowed: only the missing connection stops it
        await client.request("sessions.delete", ok)
    assert exc.value.sent is False


async def test_title_prepare_is_allowed_and_nothing_else_of_its_family():
    client = _client()
    with pytest.raises(OrchestratorRequestError):  # allowed: only the missing connection stops it
        await client.request("sessions.title.prepare", {"agentId": "main", "message": "hi"})
    for params in ({"agentId": "main", "message": "hi", "model": "other/model"},
                   {"agentId": "main", "message": "hi", "catalogId": "c"},
                   {"agentId": "main", "message": "hi", "incognito": True},
                   {"agentId": "main"}, {"message": "hi"}, {}):
        with pytest.raises(ValueError):  # no caller picks the model that runs
            await client.request("sessions.title.prepare", params)
    for method in ("sessions.title.set", "sessions.create", "sessions.title"):
        with pytest.raises(ValueError):
            await client.request(method, {})


async def test_plugin_method_payload_round_trip():
    client = _client()
    ws = _FakeWs(client, {"type": "res", "ok": True, "payload": {"call": None}})
    client._ws = ws  # type: ignore[assignment]
    assert await client.request("fogar.nextCall", {"waitMs": 55000}, 60.0) == {"call": None}
    assert ws.sent[0]["method"] == "fogar.nextCall"
    assert ws.sent[0]["params"] == {"waitMs": 55000}


async def test_rejection_exposes_safe_upstream_code_only(caplog):
    client = _client()
    client._ws = _FakeWs(client, {  # type: ignore[assignment]
        "type": "res", "ok": False,
        "error": {"code": "INVALID_REQUEST", "message": "unknown method: fogar.hello"},
    })
    with pytest.raises(OrchestratorRequestError) as exc:
        await client.request("fogar.hello", {})
    assert str(exc.value) == "orchestrator_error"
    assert exc.value.upstream_code == "INVALID_REQUEST"
    assert "unknown method" not in caplog.text


async def test_rejection_with_unsafe_code_is_unspecified():
    client = _client()
    client._ws = _FakeWs(client, {  # type: ignore[assignment]
        "type": "res", "ok": False, "error": {"code": "no vale con espacios"},
    })
    with pytest.raises(OrchestratorRequestError) as exc:
        await client.request("fogar.hello", {})
    assert exc.value.upstream_code == "unspecified"


class _DroppingWs:
    """Una conexión que no contesta y se cierra cuando el test lo dice."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.drop = asyncio.Event()

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self.drop.wait()
        raise StopAsyncIteration


async def test_a_drop_ends_a_long_poll_at_once():
    """Una espera larga del plugin no cuelga hasta su plazo si cae la conexión."""
    client = _client()
    ws = _DroppingWs()
    client._ws = ws  # type: ignore[assignment]
    listener = asyncio.create_task(client._listen())
    poll = asyncio.create_task(client.request("fogar.nextCall", {"waitMs": 55000}, 60.0))
    while not ws.sent:
        await asyncio.sleep(0)
    ws.drop.set()
    with pytest.raises(OrchestratorRequestError) as exc:
        await asyncio.wait_for(poll, 2.0)
    await listener
    assert str(exc.value) == "orchestrator_disconnected"
    assert exc.value.timed_out is False


async def test_a_timeout_writing_the_frame_is_not_a_wait_timeout():
    """`timed_out` es solo que venció la espera de la respuesta; un `TimeoutError` al escribir
    la petición (conexión atascada) no lo es."""

    class _StuckWs:
        async def send(self, raw: str) -> None:
            raise TimeoutError

    client = _client()
    client._ws = _StuckWs()  # type: ignore[assignment]
    with pytest.raises(OrchestratorRequestError) as exc:
        await client.request("fogar.nextCall", {"waitMs": 55000}, 60.0)
    assert str(exc.value) == "orchestrator_unavailable"
    assert exc.value.timed_out is False


async def test_a_timeout_with_the_connection_alive_is_not_a_drop():
    """Sin respuesta a tiempo y la conexión viva: el mismo código hacia las rutas, pero
    `timed_out` para que el enlace del plugin no lo trate como una caída."""
    client = _client()
    client._ws = _DroppingWs()  # type: ignore[assignment]
    with pytest.raises(OrchestratorRequestError) as exc:
        await client.request("fogar.nextCall", {"waitMs": 55000}, 0.01)
    assert str(exc.value) == "orchestrator_unavailable"
    assert exc.value.timed_out is True


@pytest.mark.parametrize(("method", "logged"), [
    ("chat.history", True), ("sessions.list", True), ("sessions.groups.list", False),
])
async def test_a_slow_read_is_logged_with_its_time_and_nothing_else(monkeypatch, caplog, method, logged):
    monkeypatch.setattr("fogar_gateway.services.openclaw.client.SLOW_READ_S", 0.0)
    client = _client()
    client._ws = _FakeWs(client, {"ok": True, "payload": {"messages": ["secreto"]}})  # type: ignore[assignment]
    with caplog.at_level(logging.INFO):
        await client.request(method, {"sessionKey": "agent:main:fogar-privada"})
    slow = [r.getMessage() for r in caplog.records if "slow" in r.getMessage()]
    assert len(slow) == logged
    if logged:
        assert re.fullmatch(rf"OpenClaw {re.escape(method)} was slow \(\d+ ms\)", slow[0])


async def test_a_fast_read_is_not_logged(caplog):
    client = _client()
    client._ws = _FakeWs(client, {"ok": True, "payload": {}})  # type: ignore[assignment]
    with caplog.at_level(logging.INFO):
        await client.request("chat.history", {"sessionKey": "k"})
    assert not caplog.records
