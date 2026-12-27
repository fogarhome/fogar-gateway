"""El enlace con el plugin «Fogar» de OpenClaw (#480): hello, catálogo, esperas largas y
resultados, contra un orquestador falso."""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.conversations import Conversation, ConversationIndex
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.tools import plugin_link as link_mod
from fogar_gateway.services.tools.calls import CallResult, PluginCall
from fogar_gateway.services.tools.catalog import CheckResult, DeviceCatalog, ToolCatalog, ToolSpec
from fogar_gateway.services.tools.plugin_link import PluginLink

SCHEMA = {"type": "object", "properties": {"action": {"type": "string"}}}
HELLO = {"version": "1.0.0", "families": {"tv": ["tv_activity", "tv_netflix", "tv_off"]}}


class FakeOrchestrator:
    """`request()` por método: hello y catálogo con respuesta fija (o excepción), nextCall
    de una cola que el test va llenando (dict o excepción)."""

    def __init__(self) -> None:
        self.hello: dict | Exception = dict(HELLO)
        self.catalog_error: Exception | None = None
        self.result_error: Exception | None = None
        self.calls: list[tuple[str, dict, float]] = []
        self.polls: asyncio.Queue[dict | Exception] = asyncio.Queue()
        self.open_polls = 0
        self.catalogs: list[dict] = []
        self.results: list[dict] = []
        self.result_sent = asyncio.Event()

    def methods(self, name: str) -> list[dict]:
        return [p for m, p, _ in self.calls if m == name]

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        self.calls.append((method, params, timeout))
        if method == "fogar.hello":
            if isinstance(self.hello, Exception):
                raise self.hello
            return self.hello
        if method == "fogar.catalog":
            if self.catalog_error is not None:
                raise self.catalog_error
            self.catalogs.append(params)
            return {"ok": True}
        if method == "fogar.result":
            if self.result_error is not None:
                raise self.result_error
            self.results.append(params)
            self.result_sent.set()
            return {"ok": True}
        if method == "fogar.nextCall":
            self.open_polls += 1
            try:
                item = await self.polls.get()
            finally:
                self.open_polls -= 1
            if isinstance(item, Exception):
                raise item
            return item
        raise AssertionError(method)


class FakeCalls:
    def __init__(self) -> None:
        self.handled: list[PluginCall] = []
        self.checked: list[PluginCall] = []
        self.check_result: CheckResult | Exception = CheckResult("allow")
        self.failed: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}

    async def handle(self, call: PluginCall) -> CallResult:
        self.handled.append(call)
        gate = self.gates.get(call.call_id)
        if gate is not None:
            await gate.wait()
        return CallResult(True, result={"done": call.call_id})

    async def check(self, call: PluginCall) -> CheckResult:
        self.checked.append(call)
        if isinstance(self.check_result, Exception):
            raise self.check_result
        return self.check_result

    def fail_all(self, outcome: str) -> None:
        self.failed.append(outcome)


class Gate:
    """Un `sleep` falso: apunta cuánto se pidió y espera a que el test lo suelte."""

    def __init__(self) -> None:
        self.asked: list[float] = []
        self._release = asyncio.Event()

    async def __call__(self, seconds: float) -> None:
        self.asked.append(seconds)
        await self._release.wait()
        self._release.clear()

    def release(self) -> None:
        self._release.set()


def client(cid: str = "tv1", user: str | None = None) -> Client:
    return Client(id=cid, key_hash="h", is_active=True, user_id=user, home_id="home")


def spec(name: str, *, confirm: bool = False, level: str = "operate") -> ToolSpec:
    return ToolSpec(name, f"{name} desc", SCHEMA, confirm, 20, level)  # type: ignore[arg-type]


def wire_call(call_id: str = "p1", tool: str = "tv_netflix") -> dict:
    return {
        "call": {
            "callId": call_id,
            "toolCallId": "tc-" + call_id,
            "tool": tool,
            "args": {"action": "play"},
            "sessionKey": "agent:main:fogar-house",
            "agentId": "main",
            "runId": "r1",
        }
    }


async def until(cond, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("condición no cumplida a tiempo")
        await asyncio.sleep(0.005)


@pytest.fixture
def env():
    orch = FakeOrchestrator()
    calls = FakeCalls()
    catalog = ToolCatalog()
    catalog.note_owner("tv", "tv1")  # `tv` es de la tele `tv1` (lo que guarda `claim_family`)
    index = ConversationIndex()
    now = datetime.now(UTC)
    index.add(Conversation("house", "panel", "main", "agent:main:fogar-house", "panel", None, "home", None, now))
    index.add(Conversation("mine", "phone", "main", "agent:main:fogar-mine", "panel", None, "home", "u1", now))
    gate = Gate()
    link = PluginLink(orch, calls, catalog, index, sleep=gate, debounce_s=0.01)
    return orch, calls, catalog, index, gate, link


async def test_two_polls_open(env):
    orch, _, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        polls = [(p, t) for m, p, t in orch.calls if m == "fogar.nextCall"]
        assert polls == [({"waitMs": 25000, "catalogAware": True}, 30.0)] * 2
        assert link.state()["status"] == "ok"
        assert link.state()["version"] == "1.0.0"
        assert link.known() == {"tv": frozenset({"tv_activity", "tv_netflix", "tv_off"})}
    finally:
        await link.aclose()


async def test_need_catalog_resends_it_once_per_burst(env):
    """Un plugin recién recargado pide su catálogo con `needCatalog`: un envío más, coalescido, y
    una espera sin la clave no manda nada."""
    orch, _, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)  # el del hello
        orch.polls.put_nowait({"call": None, "needCatalog": True})
        orch.polls.put_nowait({"call": None, "needCatalog": True})  # las dos esperas a la vez
        await until(lambda: len(orch.catalogs) == 2)
        orch.polls.put_nowait({"call": None})
        orch.polls.put_nowait({"call": None, "needCatalog": "yes"})  # solo `true` cuenta
        await until(lambda: orch.open_polls == 2 and orch.polls.empty())
        await asyncio.sleep(0.05)  # más que el debounce
        assert len(orch.catalogs) == 2
    finally:
        await link.aclose()


async def test_need_catalog_says_hello_again(env):
    """El plugin que pide catálogo es otra instancia: puede ser otra versión, instalada
    directamente en OpenClaw. Sin otro hello, sus familias nuevas no se ofrecían nunca."""
    orch, _, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)
        orch.hello = {**HELLO, "version": "1.1.0"}
        orch.polls.put_nowait({"call": None, "needCatalog": True})
        await until(lambda: link.state()["version"] == "1.1.0" and len(orch.catalogs) == 2)
        await until(lambda: orch.open_polls == 2)  # las esperas siguen: ninguna llamada se pierde
    finally:
        await link.aclose()


async def test_need_catalog_with_a_failed_hello_recovers(env):
    orch, _, _, _, gate, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)
        orch.hello = OrchestratorRequestError("orchestrator_error")
        orch.polls.put_nowait({"call": None, "needCatalog": True})
        await until(lambda: link.state()["status"] == link_mod.ERROR and orch.open_polls == 0)
        orch.hello = {**HELLO, "version": "1.1.0"}
        link.on_reconnected()
        await until(lambda: link.state()["version"] == "1.1.0" and orch.open_polls == 2)
    finally:
        await link.aclose()


async def test_need_catalog_in_a_loop_is_at_most_one_send_per_window(env):
    """Un plugin que contesta `needCatalog` en el acto, una y otra vez, no provoca más de un
    envío por ventana de `NEED_CATALOG_MIN_S`."""
    orch, calls, catalog, index, gate, _ = env
    now = [1000.0]
    link = PluginLink(orch, calls, catalog, index, sleep=gate, debounce_s=0.01, clock=lambda: now[0])
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)  # el del hello
        for _ in range(5):  # cada una después del debounce: sin freno, un envío por respuesta
            orch.polls.put_nowait({"call": None, "needCatalog": True})
            await until(lambda: orch.open_polls == 2 and orch.polls.empty())
            await asyncio.sleep(0.05)
        assert len(orch.catalogs) == 2
        now[0] += link_mod.NEED_CATALOG_MIN_S  # pasa la ventana: el siguiente sí se atiende
        orch.polls.put_nowait({"call": None, "needCatalog": True})
        await until(lambda: len(orch.catalogs) == 3)
    finally:
        await link.aclose()


async def test_refresh_says_hello_again_and_resends_the_catalog(env):
    """Tras instalar el plugin: otro hello, su versión y el catálogo; None si no contesta bien."""
    orch, _, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)
        orch.hello = {**HELLO, "version": "1.1.0"}
        assert await link.refresh() == "1.1.0"
        assert link.state()["version"] == "1.1.0"
        await until(lambda: len(orch.catalogs) >= 2 and orch.open_polls == 2)
        orch.hello = OrchestratorRequestError("orchestrator_error")
        assert await link.refresh() is None
    finally:
        await link.aclose()


async def test_failed_refresh_does_not_leave_the_link_stuck(env):
    """Un `refresh()` fallido (OpenClaw recargando) despierta al supervisor: reintenta el hello y,
    cuando el plugin contesta, el estado vuelve a `ok` y llega un catálogo nuevo."""
    orch, _, _, _, gate, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)
        orch.hello = OrchestratorRequestError("orchestrator_error", upstream_code="BOOM")
        assert await link.refresh() is None
        assert link.state()["status"] == "error"
        await until(lambda: gate.asked == [30.0])  # el supervisor rehízo el ciclo y espera
        orch.hello = {**HELLO, "version": "1.1.0"}
        gate.release()
        await until(lambda: link.state()["status"] == "ok" and len(orch.catalogs) == 2)
        assert link.state()["version"] == "1.1.0"
    finally:
        await link.aclose()


async def test_known_is_empty_before_hello(env):
    orch, _, _, _, _, link = env
    orch.hello = OrchestratorRequestError("orchestrator_unavailable")
    assert link.known() == {}
    link.start()
    try:
        await until(lambda: orch.methods("fogar.hello"))
        assert link.known() == {}
        assert link.state()["status"] == "unknown"
    finally:
        await link.aclose()


async def test_call_dispatched_and_result_sent(env):
    orch, calls, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.polls.put_nowait(wire_call("p1"))
        await asyncio.wait_for(orch.result_sent.wait(), 2)
        [handled] = calls.handled
        assert (handled.call_id, handled.tool, handled.args) == ("p1", "tv_netflix", {"action": "play"})
        assert (handled.session_key, handled.agent_id, handled.run_id) == (
            "agent:main:fogar-house", "main", "r1",
        )
        assert handled.tool_call_id == "tc-p1"  # what a plugin approval guards
        assert orch.results == [{"callId": "p1", "ok": True, "result": {"done": "p1"}}]
        # Atendida la llamada, vuelve a haber dos esperas abiertas.
        await until(lambda: orch.open_polls == 2)
    finally:
        await link.aclose()


async def test_slow_call_does_not_block_other_poll(env):
    orch, calls, _, _, _, link = env
    calls.gates["slow"] = asyncio.Event()
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.polls.put_nowait(wire_call("slow"))
        await until(lambda: len(calls.handled) == 1)
        orch.polls.put_nowait(wire_call("fast"))
        await until(lambda: len(orch.results) == 1)
        assert orch.results[0]["callId"] == "fast"
        calls.gates["slow"].set()
        await until(lambda: len(orch.results) == 2)
    finally:
        await link.aclose()


async def test_result_failure_is_dropped(env, caplog):
    orch, calls, _, _, _, link = env
    orch.result_error = OrchestratorRequestError("orchestrator_error")
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.polls.put_nowait(wire_call("p1"))
        await until(lambda: len(orch.methods("fogar.result")) == 1)
        await until(lambda: orch.open_polls == 2)
        assert link.state()["status"] == "ok"
    finally:
        await link.aclose()
    assert "play" not in caplog.text


async def test_disconnected_outcome_is_not_sent(env):
    orch, calls, _, _, _, link = env

    async def handle(call: PluginCall) -> CallResult:
        calls.handled.append(call)
        return CallResult(False, error="orchestrator_disconnected")

    calls.handle = handle  # type: ignore[method-assign]
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.polls.put_nowait(wire_call("p1"))
        await until(lambda: len(calls.handled) == 1)
        await asyncio.sleep(0.05)
        assert orch.methods("fogar.result") == []
    finally:
        await link.aclose()


async def test_missing_plugin_logs_once_and_retries_from_5s_up_to_300s(env, caplog):
    """OpenClaw recién arrancado carga el plugin segundos después del primer hello: el
    reintento empieza en 5 s y dobla hasta 300 s (antes, 5 min sin herramientas)."""
    orch, _, _, _, gate, link = env
    orch.hello = OrchestratorRequestError("orchestrator_error", upstream_code="INVALID_REQUEST")
    caplog.set_level(logging.INFO, logger=link_mod.__name__)
    link.start()
    try:
        await until(lambda: len(gate.asked) == 1)
        assert gate.asked == [5.0]
        assert link.state()["status"] == "missing"
        assert link.known() == {}
        for n in range(2, 9):
            gate.release()
            await until(lambda n=n: len(orch.methods("fogar.hello")) == n and len(gate.asked) == n)
        assert gate.asked == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
        assert orch.methods("fogar.nextCall") == []
        assert orch.methods("fogar.catalog") == []
        missing_lines = [r for r in caplog.records if "plugin" in r.getMessage() and "no está" in r.getMessage()]
        assert len(missing_lines) == 1

        # Se instala el plugin y OpenClaw se reinicia: la reconexión lo prueba en el acto.
        orch.hello = dict(HELLO)
        link.on_reconnected()
        await until(lambda: orch.open_polls == 2)
        assert link.state()["status"] == "ok"

        # Un hello bueno reinicia la cuenta: si vuelve a faltar, otra vez desde 5 s.
        orch.hello = OrchestratorRequestError("orchestrator_error", upstream_code="INVALID_REQUEST")
        link.on_reconnected()
        await until(lambda: len(gate.asked) == 9)
        assert gate.asked[-1] == 5.0
    finally:
        await link.aclose()


async def test_reconnect_resends_hello_and_catalog(env):
    orch, _, catalog, _, _, link = env
    catalog.put(client(), DeviceCatalog("tv", (spec("tv_netflix"),), ()), 0.0)
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)
        # OpenClaw cae: las esperas fallan; luego vuelve.
        for _ in range(2):
            orch.polls.put_nowait(OrchestratorRequestError("orchestrator_unavailable"))
        await until(lambda: orch.open_polls == 0)
        link.on_reconnected()
        await until(lambda: len(orch.methods("fogar.hello")) == 2)
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 2)
        assert orch.catalogs[1]["tools"][0]["name"] == "tv_netflix"
    finally:
        await link.aclose()


async def test_disconnect_fails_pending(env):
    orch, calls, _, _, gate, link = env
    calls.gates["slow"] = asyncio.Event()
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.polls.put_nowait(wire_call("slow"))
        await until(lambda: len(calls.handled) == 1)
        orch.polls.put_nowait(OrchestratorRequestError("orchestrator_disconnected"))
        orch.polls.put_nowait(OrchestratorRequestError("orchestrator_unavailable"))
        await until(lambda: orch.open_polls == 0)
        # Una sola vez por caída, aunque fallen las dos esperas.
        assert calls.failed == ["orchestrator_disconnected"]
        assert link.state()["status"] == "unknown"
        # La llamada en vuelo no se cancela: la cierra `fail_all` en el `ToolCalls` real.
        assert not calls.gates["slow"].is_set()
        # Sin reconexión, reintenta despacio.
        await until(lambda: len(gate.asked) == 1)
        assert gate.asked == [30.0]
        gate.release()
        await until(lambda: orch.open_polls == 2)
        assert calls.failed == ["orchestrator_disconnected"]
    finally:
        calls.gates["slow"].set()
        await link.aclose()


async def test_poll_timeout_with_connection_alive_reopens_at_once(env):
    """Una espera que agota su plazo con la conexión viva no es una caída: se reabre en el
    acto, sin `fail_all`, sin cerrar la otra espera y sin la pausa de 30 s."""
    orch, calls, _, _, gate, link = env
    calls.gates["slow"] = asyncio.Event()
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.polls.put_nowait(wire_call("slow"))
        await until(lambda: len(calls.handled) == 1 and orch.open_polls == 2)
        orch.polls.put_nowait(
            OrchestratorRequestError("orchestrator_unavailable", timed_out=True)
        )
        await until(lambda: len(orch.methods("fogar.nextCall")) == 4 and orch.open_polls == 2)
        assert calls.failed == []
        assert gate.asked == []
        assert link.state()["status"] == "ok"
        assert not calls.gates["slow"].is_set()
    finally:
        calls.gates["slow"].set()
        await link.aclose()


async def test_hello_timeout_is_error_not_drop(env):
    orch, calls, _, _, gate, link = env
    orch.hello = OrchestratorRequestError("orchestrator_unavailable", timed_out=True)
    link.start()
    try:
        await until(lambda: len(gate.asked) == 1)
        assert gate.asked == [30.0]
        assert link.state()["status"] == "error"
        assert calls.failed == []
    finally:
        await link.aclose()


async def test_known_survives_a_drop_and_an_error(env):
    """Tras una caída o un hello fallido se conserva el último `known` bueno; solo un
    plugin que falta lo vacía."""
    orch, _, _, _, gate, link = env
    known = {"tv": frozenset({"tv_activity", "tv_netflix", "tv_off"})}
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        orch.hello = OrchestratorRequestError("orchestrator_unavailable")
        for _ in range(2):
            orch.polls.put_nowait(OrchestratorRequestError("orchestrator_disconnected"))
        await until(lambda: orch.open_polls == 0 and len(gate.asked) == 1)
        assert link.state()["status"] == "unknown"
        assert link.known() == known
        orch.hello = OrchestratorRequestError("orchestrator_error", upstream_code="BOOM")
        gate.release()
        await until(lambda: len(gate.asked) == 2)
        assert link.state()["status"] == "error"
        assert link.known() == known
        orch.hello = OrchestratorRequestError("orchestrator_error", upstream_code="INVALID_REQUEST")
        gate.release()
        await until(lambda: len(gate.asked) == 3)
        assert link.state()["status"] == "missing"
        assert link.known() == {}
    finally:
        await link.aclose()


async def test_catalog_sent_waits_for_the_hello_after_a_drop(env):
    orch, _, catalog, _, _, link = env
    catalog.put(client(), DeviceCatalog("tv", (spec("tv_netflix"),), ()), 0.0)
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
        for _ in range(2):
            orch.polls.put_nowait(OrchestratorRequestError("orchestrator_unavailable"))
        await until(lambda: link.state()["status"] == "unknown")
        waiting = asyncio.create_task(link.catalog_sent())
        await asyncio.sleep(0.05)
        assert not waiting.done()
        link.on_reconnected()
        await asyncio.wait_for(waiting, 2)
        assert len(orch.catalogs) == 2
    finally:
        await link.aclose()


async def test_catalog_coalesced(env):
    orch, _, catalog, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.catalogs) == 1)
        for i in range(10):
            catalog.put(client(f"tv{i}"), DeviceCatalog("tv", (spec("tv_netflix"),), ()), 0.0)
            link.catalog_changed()
        await until(lambda: len(orch.catalogs) == 2)
        await asyncio.sleep(0.05)
        assert len(orch.catalogs) == 2
    finally:
        await link.aclose()


async def test_confirm_tools_not_sent(env):
    orch, _, catalog, index, _, link = env
    catalog.put(
        client("tv1"),
        DeviceCatalog("tv", (spec("tv_netflix"), spec("tv_off", confirm=True)), ()),
        0.0,
    )
    catalog.put(
        client("phone", user="u1"),
        DeviceCatalog("phone", (spec("ph_ring", level="read"),), ()), 0.0,
    )
    catalog.disconnected("phone", time.monotonic())  # en su gracia: sale como offline
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
    finally:
        await link.aclose()
    [payload] = orch.catalogs
    assert payload["tools"] == [
        {
            "name": "tv_netflix", "description": "tv_netflix desc", "input_schema": SCHEMA,
            "timeout_s": 20, "level": "operate", "online": True, "visibility": "household",
        },
        {
            "name": "ph_ring", "description": "ph_ring desc", "input_schema": SCHEMA,
            "timeout_s": 20, "level": "read", "online": False, "visibility": "person:u1",
        },
    ]
    # Cada audiencia es un TEXTO, como en 5.3: el plugin 0.1.0 rechaza el catálogo entero si un
    # valor no lo es. El rol no viaja aquí.
    assert payload["audiences"] == {
        "agent:main:fogar-house": "household",
        "agent:main:fogar-mine": "person:u1",
    }
    assert all(isinstance(v, str) for v in payload["audiences"].values())


@pytest.mark.parametrize(
    ("capabilities", "sent"),
    [
        (None, ["tv_state", "tv_netflix"]),  # plugin ≤ 0.4.0: no capabilities
        (["something_else"], ["tv_state", "tv_netflix"]),
        ("sensitive_approval", ["tv_state", "tv_netflix"]),  # not a list: ignored
        (["sensitive_approval"], ["tv_state", "tv_netflix", "tv_type"]),
    ],
)
async def test_sensitive_only_to_a_plugin_that_asks_for_approval(env, capabilities, sent):
    # `manage` never; `sensitive` only if `fogar.hello` says `sensitive_approval` (C1, C7).
    orch, _, catalog, _, _, link = env
    if capabilities is not None:
        orch.hello = {**HELLO, "capabilities": capabilities}
    tools = (spec("tv_state", level="read"), spec("tv_netflix"),
             spec("tv_type", level="sensitive"), spec("tv_admin_link", level="manage"))
    catalog.put(client("tv1"), DeviceCatalog("tv", tools, ()), 0.0)
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
    finally:
        await link.aclose()
    assert [t["name"] for t in orch.catalogs[0]["tools"]] == sent


async def test_tools_above_the_agent_ceiling_are_not_sent(env):
    # El agente nunca podrá usar `sensitive`/`manage` (techo `operate`): no se le ofrecen.
    orch, _, catalog, _, _, link = env
    tools = (spec("tv_state", level="read"), spec("tv_netflix"),
             spec("tv_type", level="sensitive"), spec("tv_admin_link", level="manage"))
    catalog.put(client("tv1"), DeviceCatalog("tv", tools, ()), 0.0)
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
    finally:
        await link.aclose()
    assert [t["name"] for t in orch.catalogs[0]["tools"]] == ["tv_state", "tv_netflix"]


async def test_tools_disabled_by_an_admin_are_not_sent(env):
    orch, _, catalog, _, _, link = env
    catalog.put(client("tv1"), DeviceCatalog("tv", (spec("tv_netflix"), spec("tv_power")), ()), 0.0)
    catalog.set_enabled("tv1", "tv_power", False)
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
    finally:
        await link.aclose()
    assert [t["name"] for t in orch.catalogs[0]["tools"]] == ["tv_netflix"]


def test_audiences_last_7_days_newest_first_at_most_200():
    """Solo las conversaciones con actividad en los últimos 7 días, de la más reciente a la
    más antigua, como mucho 200."""
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    def conv(i: int, ago: timedelta | None) -> Conversation:
        at = now - ago if ago is not None else None
        return Conversation(f"c{i}", "tv", "main", f"agent:main:fogar-c{i}", "panel", None, "home", None, at)

    index = ConversationIndex()
    index.add(conv(0, timedelta(days=7, seconds=1)))  # fuera del corte
    index.add(conv(1, None))  # sin actividad conocida: fuera
    index.add(conv(2, timedelta(days=7)))  # justo en el corte: dentro
    for i in range(3, 202):  # 199 más: con c2, justo 200
        index.add(conv(i, timedelta(minutes=i)))
    link = PluginLink(FakeOrchestrator(), FakeCalls(), ToolCatalog(), index, now=lambda: now)
    audiences = link._catalog_payload()["audiences"]
    assert all(a == "household" for a in audiences.values())
    assert link_mod.AUDIENCE_DAYS == 7 and link_mod.MAX_AUDIENCES == 200
    assert list(audiences) == [f"agent:main:fogar-c{i}" for i in (*range(3, 202), 2)]
    index.add(conv(500, timedelta(seconds=1)))  # la más reciente entra y echa a la más antigua
    audiences = link._catalog_payload()["audiences"]
    assert next(iter(audiences)) == "agent:main:fogar-c500"
    assert len(audiences) == 200 and "agent:main:fogar-c2" not in audiences


async def test_catalog_push_failure_is_logged_and_retried_on_next_change(env):
    orch, _, _, _, _, link = env
    orch.catalog_error = OrchestratorRequestError("orchestrator_error")
    link.start()
    try:
        await until(lambda: orch.open_polls == 2 and len(orch.methods("fogar.catalog")) == 1)
        orch.catalog_error = None
        link.catalog_changed()
        await until(lambda: len(orch.catalogs) == 1)
        assert link.state()["status"] == "ok"
    finally:
        await link.aclose()


async def test_new_conversation_is_pushed(env):
    orch, _, _, index, _, link = env
    index.on_change = link.catalog_changed
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
        index.add(Conversation(
            "n", "panel", "main", "agent:main:fogar-n", "panel", None, "home", None, datetime.now(UTC)
        ))
        await until(lambda: len(orch.catalogs) == 2)
        assert "agent:main:fogar-n" in orch.catalogs[1]["audiences"]
    finally:
        await link.aclose()


async def test_malformed_hello_is_error(env):
    orch, _, _, _, gate, link = env
    orch.hello = {"version": 3, "families": "tv"}
    link.start()
    try:
        await until(lambda: len(gate.asked) == 1)
        assert link.state()["status"] == "error"
        assert link.known() == {}
    finally:
        await link.aclose()


async def test_unknown_tools_bounded_and_cleared_when_known(env):
    orch, _, _, _, _, link = env
    link.note_unknown([f"t{i}" for i in range(100)] + ["tv_netflix"])
    unknown = link.state()["unknown_tools"]
    assert len(unknown) == 64
    assert unknown[-1] == "tv_netflix"
    link.start()
    try:
        await until(lambda: link.state()["status"] == "ok")
        assert "tv_netflix" not in link.state()["unknown_tools"]
    finally:
        await link.aclose()


async def test_aclose_closes_in_flight_calls_without_sending(env):
    orch, calls, _, _, _, link = env
    calls.gates["slow"] = asyncio.Event()

    async def handle(call: PluginCall) -> CallResult:
        calls.handled.append(call)
        try:
            await calls.gates["slow"].wait()
        except asyncio.CancelledError:
            raise
        return CallResult(False, error="orchestrator_disconnected")

    calls.handle = handle  # type: ignore[method-assign]
    orig_fail = calls.fail_all

    def fail_all(outcome: str) -> None:
        orig_fail(outcome)
        calls.gates["slow"].set()

    calls.fail_all = fail_all  # type: ignore[method-assign]
    link.start()
    await until(lambda: orch.open_polls == 2)
    orch.polls.put_nowait(wire_call("slow"))
    await until(lambda: len(calls.handled) == 1)
    await link.aclose()
    assert calls.failed == ["orchestrator_disconnected"]
    assert orch.methods("fogar.result") == []
    assert orch.open_polls == 0


def test_default_intervals():
    assert link_mod.MISSING_FIRST_RETRY_S == 5.0
    assert link_mod.MISSING_RETRY_S == 300.0
    assert link_mod.POLL_WAIT_MS == 25000  # el tope del plugin 0.3.0
    assert link_mod.POLL_TIMEOUT_S == 30.0


def test_conversation_index_on_change_and_iteration():
    index = ConversationIndex()
    fired: list[int] = []
    index.on_change = lambda: fired.append(1)
    a = Conversation("a", "c", "main", "agent:main:fogar-a", "panel", None, "home", None)
    index.add(a)
    index.add(a)  # la misma: sin aviso
    assert fired == [1]
    index.replace_all([a])
    assert fired == [1, 1]
    assert list(index) == [a]


async def test_null_args_are_empty_and_bad_args_go_through_handle(env):
    """Unos args que no son objeto pasan igual por `handle` (que los rechaza como
    `invalid_args` y los registra en `tool_calls`)."""
    orch, calls, _, _, _, link = env

    async def handle(call: PluginCall) -> CallResult:
        calls.handled.append(call)
        if not isinstance(call.args, dict):
            return CallResult(False, error="invalid_args")
        return CallResult(True, result={"done": call.call_id})

    calls.handle = handle  # type: ignore[method-assign]
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        null_args = wire_call("n")
        null_args["call"]["args"] = None
        bad_args = wire_call("b")
        bad_args["call"]["args"] = ["x"]
        orch.polls.put_nowait(null_args)
        orch.polls.put_nowait(bad_args)
        await until(lambda: len(orch.results) == 2)
        assert sorted((c.call_id, c.args) for c in calls.handled) == [("b", ["x"]), ("n", {})]
        assert {"callId": "b", "ok": False, "error": "invalid_args"} in orch.results
    finally:
        await link.aclose()


# --- tools the gateway serves, and the per-call approval query ---------------------------------

HA_HELLO = {**HELLO, "families": {**HELLO["families"], "ha": ["ha_plain", "ha_checked"]}}


async def _gateway_tool_names(env, hello: dict, *, known_tools: tuple[str, ...] = ("ha_plain", "ha_checked")):
    """The tools in the first `fogar.catalog` for a plugin that said `hello`."""
    orch, _, catalog, _, _, link = env
    orch.hello = hello

    async def handler(call):
        return None

    async def check(call):
        return CheckResult("allow")

    if "ha_plain" in known_tools:
        catalog.register_gateway_tool("ha", spec("ha_plain"), handler)
    if "ha_checked" in known_tools:
        catalog.register_gateway_tool("ha", spec("ha_checked"), handler, check=check)
    link.start()
    try:
        await until(lambda: len(orch.catalogs) == 1)
    finally:
        await link.aclose()
    return {t["name"]: t for t in orch.catalogs[0]["tools"]}


async def test_gateway_tools_with_check_go_only_to_a_plugin_with_call_check(env):
    with_cap = await _gateway_tool_names(env, {**HA_HELLO, "capabilities": ["call_check"]})
    assert set(with_cap) == {"ha_plain", "ha_checked"}
    assert with_cap["ha_checked"]["check"] is True and "check" not in with_cap["ha_plain"]
    assert with_cap["ha_plain"]["visibility"] == "household" and with_cap["ha_plain"]["online"] is True


@pytest.mark.parametrize("capabilities", [None, [], ["sensitive_approval"], "call_check"])
async def test_a_plugin_without_call_check_never_gets_a_tool_with_check(env, capabilities):
    hello = dict(HA_HELLO) if capabilities is None else {**HA_HELLO, "capabilities": capabilities}
    names = await _gateway_tool_names(env, hello)
    assert set(names) == {"ha_plain"}


async def test_gateway_tools_need_the_plugin_to_know_their_family_and_name(env):
    # a plugin that does not know `ha` at all (0.5.x)
    assert await _gateway_tool_names(env, {**HELLO, "capabilities": ["call_check"]}) == {}


async def test_gateway_tool_the_plugin_does_not_list_is_not_sent(env):
    hello = {**HELLO, "families": {**HELLO["families"], "ha": ["ha_plain"]}, "capabilities": ["call_check"]}
    assert set(await _gateway_tool_names(env, hello)) == {"ha_plain"}


async def test_a_check_message_goes_to_check_and_is_answered_ok_true(env):
    orch, calls, _, _, _, link = env
    calls.check_result = CheckResult("approval", title="Open lock", description="Front door")
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        msg = wire_call("c1", "ha_checked")
        msg["call"]["kind"] = "check"
        orch.polls.put_nowait(msg)
        await asyncio.wait_for(orch.result_sent.wait(), 2)
        [checked] = calls.checked
        assert (checked.call_id, checked.tool, checked.args, checked.tool_call_id) == (
            "c1", "ha_checked", {"action": "play"}, "tc-c1",
        )
        assert (checked.session_key, checked.agent_id, checked.run_id) == (
            "agent:main:fogar-house", "main", "r1",
        )
        assert calls.handled == []
        assert orch.results == [{
            "callId": "c1", "ok": True,
            "result": {"decision": "approval", "title": "Open lock", "description": "Front door"},
        }]
    finally:
        await link.aclose()


async def test_kind_call_is_a_normal_call_and_a_missing_kind_too(env):
    orch, calls, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        explicit = wire_call("k1")
        explicit["call"]["kind"] = "call"
        orch.polls.put_nowait(explicit)
        orch.polls.put_nowait(wire_call("k2"))
        await until(lambda: len(orch.results) == 2)
        assert sorted(c.call_id for c in calls.handled) == ["k1", "k2"] and calls.checked == []
    finally:
        await link.aclose()


async def test_an_unknown_kind_is_answered_with_a_generic_error_and_runs_nothing(env, caplog):
    orch, calls, _, _, _, link = env
    link.start()
    try:
        await until(lambda: orch.open_polls == 2)
        msg = wire_call("u1")
        msg["call"]["kind"] = "secret-kind-" + "x" * 50
        with caplog.at_level(logging.DEBUG):
            orch.polls.put_nowait(msg)
            await asyncio.wait_for(orch.result_sent.wait(), 2)
        assert orch.results == [{"callId": "u1", "ok": False, "error": "unsupported_kind"}]
        assert calls.handled == [] and calls.checked == []
        assert "secret-kind" not in caplog.text
    finally:
        await link.aclose()
