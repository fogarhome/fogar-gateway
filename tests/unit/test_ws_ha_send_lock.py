"""`/ws/ha` (#464): los envíos del túnel por el único socket del puente nunca se solapan, sea
cual sea el backend de WebSocket (el `websockets` antiguo no admite dos `send` a la vez)."""

import asyncio

from fogar_gateway.api import ha_routes


class _Socket:
    """Un socket cuyo `send_json` tarda y apunta si otro entró mientras tanto."""

    def __init__(self) -> None:
        self.inside = 0
        self.overlapped = False
        self.sent: list[dict] = []

    async def send_json(self, msg: dict) -> None:
        self.inside += 1
        self.overlapped = self.overlapped or self.inside > 1
        await asyncio.sleep(0.01)
        self.sent.append(msg)
        self.inside -= 1


class _Home:
    def __init__(self) -> None:
        self.sends: list = []

    def tunnel_opened(self, owner, ha_version, send) -> None:
        self.sends.append(send)


async def test_tunnel_sends_never_overlap_on_the_socket():
    socket, home, conn = _Socket(), _Home(), object()
    lock = asyncio.Lock()
    # Dos aperturas del túnel en el mismo puente: sus `send` comparten el socket y el cerrojo.
    for _ in range(2):
        assert ha_routes._tunnel(socket, conn, home, "ha_ws_opened", {}, lock) is True  # type: ignore[arg-type]
    first, second = home.sends

    await asyncio.gather(*(send({"type": "ha_ws", "payload": {"id": n}})
                           for n, send in enumerate([first, second, first, second, first])))

    assert socket.overlapped is False
    assert [m["payload"]["id"] for m in socket.sent] == [0, 1, 2, 3, 4]  # en orden de llegada


async def test_cancelled_send_releases_the_lock():
    socket, home = _Socket(), _Home()
    lock = asyncio.Lock()
    ha_routes._tunnel(socket, object(), home, "ha_ws_opened", {}, lock)  # type: ignore[arg-type]
    (send,) = home.sends
    task = asyncio.create_task(send({"type": "ha_ws", "payload": {"id": 1}}))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not lock.locked()
    await asyncio.wait_for(send({"type": "ha_ws", "payload": {"id": 2}}), 1)
    assert [m["payload"]["id"] for m in socket.sent] == [2]
