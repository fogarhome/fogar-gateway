"""Errores estables hacia el cliente fuera de `_listen` (#228).

Servidores `websockets` REALES en el puerto 0. En cada caso se mete el marcador
`SECRET-INTERNAL` en el texto interno (excepción, `error` de OpenClaw, motivo de cierre)
y se comprueba que no llega ni al evento que ve el cliente, ni al `last_error` que expone
`/admin`, ni a ningún log (todos los niveles).

Para el operador se registra el `code` corto de OpenClaw solo si es un identificador
seguro; nunca `message` ni el cuerpo.
"""

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import pytest
import websockets

from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.openclaw.client import OpenClawClient
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.reconnecting import ReconnectingOpenClawClient
from fogar_gateway.services.openclaw.registry import TurnRegistry
from fogar_gateway.services.orchestration import OrchestratorError
from fogar_gateway.services.reconnection import ConnectionState
from tests.integration.test_openclaw_real_ws import run_turn as run_channel_turn

MARK = "SECRET-INTERNAL"
SK = "agent:main:client-a"


def _res(rid, payload=None, ok=True, error=None):
    frame = {"type": "res", "id": rid, "ok": ok, "payload": payload if payload is not None else {}}
    if error is not None:
        frame["error"] = error
    return json.dumps(frame)


class Server:
    """OpenClaw mínimo. `hello` (str | None) sustituye la respuesta a `connect`;
    `challenge` sustituye el primer frame; `on_chat` decide qué hacer con `chat.send`."""

    def __init__(self, hello=None, challenge=None, on_chat=None, agents_error=None):
        self.agents_error = agents_error
        self.hello = hello
        self.challenge = challenge
        self.on_chat = on_chat
        self._server = None
        self.port = 0

    async def __aenter__(self):
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self._server.close()
        await self._server.wait_closed()

    async def _handler(self, ws):
        first = self.challenge or json.dumps(
            {"type": "event", "event": "connect.challenge", "payload": {}}
        )
        await ws.send(first)
        try:
            async for raw in ws:
                frame = json.loads(raw)
                method, rid = frame.get("method"), frame.get("id")
                if method == "connect":
                    if self.hello is not None:
                        await ws.send(self.hello)
                    else:
                        await ws.send(
                            _res(
                                rid,
                                {
                                    "type": "hello-ok",
                                    "protocol": 4,
                                    "server": {"version": "x", "connId": "c1"},
                                    "policy": {"tickIntervalMs": 30000, "maxPayload": 1 << 20},
                                    "snapshot": {"sessionDefaults": {"defaultAgentId": "main"}},
                                },
                            )
                        )
                elif method == "agents.list" and self.agents_error is not None:
                    await ws.send(_res(rid, ok=False, error=self.agents_error))
                elif method == "agents.list":
                    await ws.send(_res(rid, {"defaultId": "main", "agents": [{"id": "main"}]}))
                elif method == "sessions.subscribe":
                    await ws.send(_res(rid, {"subscribed": True}))
                elif method == "chat.send" and self.on_chat:
                    await self.on_chat(ws, rid)
                elif method == "chat.history":  # a refused send: is the session archived? no
                    await ws.send(_res(rid, {"messages": []}))
        except websockets.ConnectionClosed:
            pass


def make_client(port):
    turns = TurnRegistry()
    hub = ChannelHub(turn_registry=turns)
    client = OpenClawClient("127.0.0.1", port, "tok", turns, FrameDispatcher(turns, hub))
    hub.orchestrator = client
    return client


async def run_turn(client):
    """A turn through its conversation's channel (5.0 PR 2b.3: /v1's path)."""
    return await run_channel_turn(client, SK, "hola")


def assert_clean(caplog, *texts):
    # Solo los loggers del gateway (`fogar_gateway.*`): la librería `websockets` registra a DEBUG los
    # frames crudos y no es código nuestro (se deja en su nivel por defecto).
    logs = "\n".join(
        r.getMessage() + (r.exc_text or "") for r in caplog.records if r.name.startswith("fogar_gateway")
    )
    assert MARK not in logs + "".join(str(t) for t in texts)


# ── res con ok:false: texto interno de OpenClaw ───────────────────────────────


async def test_res_ok_false_gives_stable_error_not_openclaw_text(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")

    async def on_chat(ws, rid):
        await ws.send(_res(rid, ok=False, error={"code": "X", "message": MARK}))

    async with Server(on_chat=on_chat) as srv:
        client = make_client(srv.port)
        await client.connect()
        try:
            events = await asyncio.wait_for(run_turn(client), 5)
        finally:
            await client.close()
    assert [e.content for e in events if e.type == "error"] == ["orchestrator_error"]
    assert_clean(caplog, events)


# ── fallos del agente con campos estructurales (#397) ─────────────────────────


def _event(event, payload):
    return json.dumps({"type": "event", "event": event, "payload": {"sessionKey": SK, "runId": "r1", **payload}})


async def test_chat_error_with_an_auth_signal_gives_orchestrator_auth_failed(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")

    async def on_chat(ws, rid):
        await ws.send(_res(rid, {"runId": "r1", "status": "started"}))
        detail = {"failoverReason": "auth", "httpStatus": 401, "providerErrorMessagePreview": MARK}
        await ws.send(_event("chat", {"seq": 1, "state": "error", "errorMessage": MARK, "errorDetail": detail}))

    async with Server(on_chat=on_chat) as srv:
        client = make_client(srv.port)
        await client.connect()
        try:
            events = await asyncio.wait_for(run_turn(client), 5)
        finally:
            await client.close()
    assert [e.content for e in events if e.type == "error"] == ["orchestrator_auth_failed"]
    assert_clean(caplog, events)


async def test_an_earlier_fallback_step_classifies_a_bare_chat_error(caplog):
    """2026-11-01: sin credenciales, la única señal estructural fue el `fallback_step`."""
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")

    async def on_chat(ws, rid):
        await ws.send(_res(rid, {"runId": "r1", "status": "started"}))
        step = {
            "phase": "fallback_step",
            "fallbackStepFromModel": "m",
            "fallbackStepFromFailureReason": "auth",
            "fallbackStepFromFailureDetail": MARK,
            "fallbackStepFinalOutcome": "chain_exhausted",
        }
        await ws.send(_event("agent", {"stream": "lifecycle", "data": step}))
        await ws.send(_event("agent", {"stream": "lifecycle", "data": {"phase": "error", "error": MARK}}))
        await ws.send(_event("chat", {"seq": 2, "state": "error", "errorMessage": MARK}))

    async with Server(on_chat=on_chat) as srv:
        client = make_client(srv.port)
        await client.connect()
        try:
            events = await asyncio.wait_for(run_turn(client), 5)
        finally:
            await client.close()
    assert [e.content for e in events if e.type == "error"] == ["orchestrator_auth_failed"]
    assert_clean(caplog, events)


# ── fallo de send: la excepción de websockets lleva el motivo del cierre ──────


async def test_send_failure_gives_stable_error_not_exception_text(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")

    async def on_chat(ws, rid):
        pass

    async with Server(on_chat=on_chat) as srv:
        client = make_client(srv.port)
        await client.connect()
        try:
            # Cierra el socket por el lado cliente con un motivo que acaba en el texto
            # de la excepción de los envíos posteriores (ConnectionClosed lo incluye).
            await client._ws.close(1000, MARK)
            events = await asyncio.wait_for(run_turn(client), 5)
        finally:
            await client.close()
    assert [e.content for e in events if e.type == "error"] == ["orchestrator_send_failed"]
    assert_clean(caplog, events)


# ── ReconnectingOpenClawClient.send ───────────────────────────────────────────


async def test_reconnecting_send_exception_gives_stable_error(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")
    inner = AsyncMock(spec=OpenClawClient)
    inner.on_disconnect = None
    inner.gateway_info = None
    inner.send.side_effect = ValueError(MARK)
    roc = ReconnectingOpenClawClient(inner, "test")
    roc._health.state = ConnectionState.CONNECTED
    with pytest.raises(OrchestratorError) as raised:
        await roc.send("hi", SK)
    assert str(raised.value) == "orchestrator_error"
    assert "ValueError" in caplog.text
    assert_clean(caplog, str(raised.value))


# ── connect: motivo estable, last_error estable, log sin texto ────────────────


async def _failed_connect(srv_kwargs, caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")
    async with Server(**srv_kwargs) as srv:
        roc = ReconnectingOpenClawClient(
            make_client(srv.port), "test", initial_backoff=0.01, max_backoff=0.02
        )
        await roc.connect()
        try:
            await asyncio.sleep(0.1)  # deja correr algún reintento del bucle
            return roc.status().last_error
        finally:
            await roc.close()


async def test_handshake_error_response_is_stable(caplog):
    hello = _res("x", ok=False, error={"message": MARK})
    last = await _failed_connect({"hello": hello}, caplog)
    assert last == "orchestrator_handshake_failed"
    assert_clean(caplog)


@pytest.mark.parametrize("payload", [json.dumps(MARK), json.dumps([MARK]), json.dumps(None)])
async def test_non_object_hello_is_stable_handshake_failure(payload, caplog):
    last = await _failed_connect({"hello": payload}, caplog)
    assert last == "orchestrator_handshake_failed"
    assert_clean(caplog)


async def test_unexpected_challenge_frame_is_stable_handshake_failure(caplog):
    challenge = json.dumps({"type": "event", "event": "other", "payload": MARK})
    last = await _failed_connect({"challenge": challenge}, caplog)
    assert last == "orchestrator_handshake_failed"
    assert_clean(caplog)


async def test_non_object_challenge_is_stable_handshake_failure(caplog):
    last = await _failed_connect({"challenge": json.dumps([MARK])}, caplog)
    assert last == "orchestrator_handshake_failed"
    assert_clean(caplog)


async def test_connect_exception_last_error_is_type_name_only(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")
    inner = AsyncMock(spec=OpenClawClient)
    inner.on_disconnect = None
    inner.connect.side_effect = OSError(MARK)
    roc = ReconnectingOpenClawClient(
        inner, "test", initial_backoff=0.01, max_backoff=0.02
    )
    await roc.connect()
    try:
        await asyncio.sleep(0.05)
        assert roc.status().last_error == "OSError"
    finally:
        await roc.close()
    assert_clean(caplog)


# ── diagnóstico para el operador: `code` seguro en el log, nunca `message` ────

EVIL_CODE = "BAD\nSECRET-INTERNAL " + "x" * 200


def _src_log(caplog):
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("fogar_gateway"))


def _no_leak(log):
    assert MARK not in log and "BAD" not in log and "xxxxx" not in log


async def test_rejected_hello_logs_safe_code_but_never_message(caplog):
    hello = _res("x", ok=False, error={"code": "INVALID_TOKEN", "message": MARK})
    await _failed_connect({"hello": hello}, caplog)
    log = _src_log(caplog)
    assert "INVALID_TOKEN" in log
    _no_leak(log)


@pytest.mark.parametrize("code", [EVIL_CODE, "a b", "", 42, None, "x" * 49])
async def test_rejected_hello_with_unsafe_code_logs_unspecified(code, caplog):
    hello = _res("x", ok=False, error={"code": code, "message": MARK})
    await _failed_connect({"hello": hello}, caplog)
    log = _src_log(caplog)
    assert "unspecified" in log
    _no_leak(log)


@pytest.mark.parametrize("error", ["just text SECRET-INTERNAL", ["SECRET-INTERNAL"], None])
async def test_rejected_hello_with_non_object_error_logs_unspecified(error, caplog):
    hello = _res("x", ok=False, error=error)
    await _failed_connect({"hello": hello}, caplog)
    log = _src_log(caplog)
    assert "unspecified" in log
    _no_leak(log)


async def test_agents_list_failure_logs_safe_code_but_never_message(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")
    async with Server(agents_error={"code": "AGENTS_DOWN", "message": MARK}) as srv:
        client = make_client(srv.port)
        await client.connect()
        await client.close()
    log = _src_log(caplog)
    assert "AGENTS_DOWN" in log
    _no_leak(log)


async def test_agents_list_failure_with_unsafe_code_logs_unspecified(caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")
    async with Server(agents_error={"code": EVIL_CODE, "message": MARK}) as srv:
        client = make_client(srv.port)
        await client.connect()
        await client.close()
    log = _src_log(caplog)
    assert "unspecified" in log
    _no_leak(log)


async def _turn_log(error, caplog):
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")

    async def on_chat(ws, rid):
        await ws.send(_res(rid, ok=False, error=error))

    async with Server(on_chat=on_chat) as srv:
        client = make_client(srv.port)
        await client.connect()
        try:
            await asyncio.wait_for(run_turn(client), 5)
        finally:
            await client.close()
    return _src_log(caplog)


async def test_res_ok_false_logs_safe_code_but_never_message(caplog):
    log = await _turn_log({"code": "RATE_LIMITED", "message": MARK}, caplog)
    assert "RATE_LIMITED" in log
    _no_leak(log)


async def test_res_ok_false_with_unsafe_code_logs_unspecified(caplog):
    log = await _turn_log({"code": EVIL_CODE, "message": MARK}, caplog)
    assert "unspecified" in log
    _no_leak(log)
