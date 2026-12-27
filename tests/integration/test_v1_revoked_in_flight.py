# ruff: noqa: F401, F811 — fixtures de otros tests del repo
"""Una petición /v1 en curso se corta al retirar o desactivar su aparato, como su WebSocket o su
dictado: el aparato no recibe nada del agente posterior a la revocación. Datos falsos: el `w` de
test_roles.py (aparato del hogar `salon`)."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.fakes.orchestrator import OrchestratorEvent
from tests.integration.test_person_agents import world
from tests.integration.test_roles import w

AFTER = "TEXTO_TRAS_REVOCAR"


@pytest.mark.parametrize(("stream", "how"), [(False, "disable"), (True, "retire"),
                                             (False, "retire"), (True, "disable")])
def test_v1_in_flight_is_cut_when_the_device_is_revoked(client, w, mock_orchestrator, stream, how):
    first, revoked = threading.Event(), threading.Event()

    async def answer(*args, **kwargs):
        yield OrchestratorEvent(type="token", content="antes ")
        first.set()
        for _ in range(500):  # hasta 5 s: el dueño revoca mientras el run sigue
            if revoked.is_set():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        yield OrchestratorEvent(type="token", content=AFTER)
        yield OrchestratorEvent(type="status", content="done")

    mock_orchestrator.stream_response = answer
    body = {"model": "", "messages": [{"role": "user", "content": "hola"}], "stream": stream}

    def ask():
        if stream:
            with client.stream("POST", "/v1/chat/completions", json=body, headers=w.salon) as r:
                return r.status_code, r.read().decode()
        r = client.post("/v1/chat/completions", json=body, headers=w.salon)
        return r.status_code, r.text

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(ask)
        assert first.wait(10), "el run no empezó"
        if how == "disable":
            rev = client.patch("/home/devices/salon", json={"is_active": False}, headers=w.sito)
        else:
            rev = client.delete("/home/devices/salon", headers=w.sito)
        revoked.set()
        status, text = pending.result(timeout=30)
    assert rev.status_code in (200, 204), rev.text
    assert AFTER not in text, (status, text[-300:])
    if stream:
        assert '"session_revoked"' in text and text.rstrip().endswith("data: [DONE]")
    else:
        assert status == 401
    from fogar_gateway.api import openai_routes

    assert not openai_routes._in_flight  # nada queda apuntado
