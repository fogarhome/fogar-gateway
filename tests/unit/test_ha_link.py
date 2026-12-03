"""`HomeAssistantLink` (#457): una conexión de HA viva por gateway; la nueva sustituye a la vieja."""

import asyncio
from datetime import UTC, datetime

import pytest

from fogar_gateway.services.ha_link import HaConnection, HomeAssistantLink
from fogar_gateway.services.stats import gateway_stats


class FakeWs:
    def __init__(self, fail: bool = False, slow: float = 0.0) -> None:
        self.scope: dict = {}
        self._slow = slow
        self.closes: list[tuple[int, str]] = []
        self._fail = fail

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._slow:
            await asyncio.sleep(self._slow)
        if self._fail:
            raise RuntimeError("socket muerto")
        self.closes.append((code, reason))


def conn(cid: str = "c1", ws: FakeWs | None = None) -> HaConnection:
    return HaConnection(
        client_id=cid,
        client_name="HA salón",
        key_fp="deadbeef",
        websocket=ws or FakeWs(),  # type: ignore[arg-type]
        connected_at=datetime(2026, 11, 30, 10, 0, tzinfo=UTC),
        ha_version="2026.11.0",
        integration_version="1.0.0",
    )


@pytest.fixture(autouse=True)
def _reset_stats():
    gateway_stats.reset()


async def test_attach_of_another_device_is_refused_while_the_bridge_lives():
    link = HomeAssistantLink()
    old, other = conn("a"), conn("b")
    await link.attach(old)
    assert await link.attach(other) is False
    assert link.current is old
    assert old.websocket.closes == []  # type: ignore[attr-defined]
    assert gateway_stats.snapshot()["home_assistant"]["replaced"] == 0
    link.detach(old)  # sin puente vivo, otro aparato entra
    assert await link.attach(other) is True and link.current is other


async def test_attach_replaces_older_connection_of_the_same_device():
    link = HomeAssistantLink()
    old, new = conn("a"), conn("a")
    await link.attach(old)
    await link.attach(new)
    assert old.websocket.closes == [(4201, "ha bridge replaced or already taken")]  # type: ignore[attr-defined]
    assert new.websocket.closes == []  # type: ignore[attr-defined]
    assert link.current is new
    assert gateway_stats.snapshot()["home_assistant"]["replaced"] == 1


async def test_dead_old_socket_does_not_break_attach():
    link = HomeAssistantLink()
    await link.attach(conn("a", FakeWs(fail=True)))
    new = conn("a")
    await link.attach(new)
    assert link.current is new
    assert gateway_stats.snapshot()["home_assistant"]["replaced"] == 1


async def test_detach_of_replaced_connection_keeps_the_new_one():
    link = HomeAssistantLink()
    a, b = conn("a"), conn("a")
    await link.attach(a)
    await link.attach(b)
    link.detach(a)
    assert link.current is b
    link.detach(b)
    assert link.current is None


async def test_revoke_only_closes_that_client():
    link = HomeAssistantLink()
    a = conn("a")
    await link.attach(a)
    await link.revoke("otro")
    assert a.websocket.closes == []  # type: ignore[attr-defined]
    await link.revoke("a")
    assert a.websocket.closes == [(4200, "credential revoked")]  # type: ignore[attr-defined]


async def test_revoke_frees_the_slot_before_the_old_socket_closes():
    link = HomeAssistantLink()
    old, new = conn("a", FakeWs(slow=0.05)), conn("b")
    await link.attach(old)
    revoking = asyncio.create_task(link.revoke("a"))
    await asyncio.sleep(0)  # el viejo aún está cerrando
    assert await link.attach(new) is True  # sin 4201 para el nuevo
    assert new.websocket.closes == []  # type: ignore[attr-defined]
    await revoking
    link.detach(old)  # el `detach` tardío del viejo no toca al nuevo
    assert link.current is new
    assert old.websocket.closes == [(4200, "credential revoked")]  # type: ignore[attr-defined]


async def test_snapshot_without_and_with_connection():
    link = HomeAssistantLink()
    assert link.snapshot() == {"connected": False}
    await link.attach(conn("a"))
    snap = link.snapshot()
    assert snap == {
        "connected": True,
        "device": {"id": "a", "name": "HA salón"},
        "since": "2026-11-30T10:00:00+00:00",
        "ha_version": "2026.11.0",
        "integration_version": "1.0.0",
    }
    assert "deadbeef" not in str(snap)


async def test_concurrent_attaches_keep_the_last_and_close_every_displaced_once():
    link = HomeAssistantLink()
    x, a, b = conn("a", FakeWs(slow=0.02)), conn("a", FakeWs(slow=0.02)), conn("a", FakeWs())
    await link.attach(x)
    await asyncio.gather(link.attach(a), link.attach(b))
    assert link.current is b
    for displaced in (x, a):
        assert displaced.websocket.closes == [(4201, "ha bridge replaced or already taken")]  # type: ignore[attr-defined]
    assert b.websocket.closes == []  # type: ignore[attr-defined]
    assert gateway_stats.snapshot()["home_assistant"]["replaced"] == 2


async def test_replacement_log_has_both_clients_and_fingerprints(caplog):
    import logging

    caplog.set_level(logging.INFO)
    link = HomeAssistantLink()
    old, new = conn("a"), conn("a")
    new.key_fp = "cafebabe"
    await link.attach(old)
    await link.attach(new)
    msg = next(r.getMessage() for r in caplog.records if "sustituida" in r.getMessage())
    for part in ("client_id=a", "fp=deadbeef", "fp=cafebabe"):
        assert part in msg
