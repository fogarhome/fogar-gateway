"""Quién está conectado ahora (#473): `services/presence.py`."""

import asyncio
import logging

from fogar_gateway.services.openclaw.registry import ClientRegistry
from fogar_gateway.services.presence import DevicePresence


def _recorder(presence: DevicePresence) -> list[tuple[str, bool]]:
    seen: list[tuple[str, bool]] = []
    presence.on_change = lambda client_id, connected, since: seen.append((client_id, connected))
    return seen


def test_first_connection_starts_a_streak_and_the_last_ends_it():
    p = DevicePresence()
    seen = _recorder(p)
    a, b = object(), object()
    assert p.connect("tv", a) is True
    since = p.connected_since("tv")
    assert since is not None
    assert p.connect("tv", b) is False  # otra conexión del mismo aparato: la misma racha
    assert p.connected_since("tv") == since
    p.disconnect("tv", a)
    assert p.connected_since("tv") == since  # le queda una
    p.disconnect("tv", b)
    assert p.connected_since("tv") is None
    assert seen == [("tv", True), ("tv", False)]
    assert p.snapshot() == {}


def test_identity_idempotent_and_stale_handles():
    p = DevicePresence()
    seen = _recorder(p)
    a = object()
    p.connect("tv", a)
    p.connect("tv", a)  # dos veces la misma: nada
    p.disconnect("tv", object())  # una que no era suya: nada
    p.disconnect("otro", a)  # de otro aparato: nada
    assert p.connected_since("tv") is not None
    p.disconnect("tv", a)
    p.disconnect("tv", a)  # dos veces: nada
    assert seen == [("tv", True), ("tv", False)]


async def test_grace_keeps_the_streak_across_a_reconnection():
    p = DevicePresence()
    seen = _recorder(p)
    first, second = object(), object()
    p.connect("web", first)
    since = p.connected_since("web")
    p.disconnect("web", first, grace=0.2)
    assert p.connected_since("web") == since  # aún dentro del margen
    assert p.connect("web", second) is False  # reconecta: misma racha, sin avisos
    await asyncio.sleep(0.3)
    assert p.connected_since("web") == since
    assert seen == [("web", True)]
    p.disconnect("web", second, grace=0.05)
    await asyncio.sleep(0.15)
    assert p.connected_since("web") is None
    assert seen == [("web", True), ("web", False)]


async def test_close_cancels_pending_disconnections():
    p = DevicePresence()
    seen = _recorder(p)
    h = object()
    p.connect("web", h)
    p.disconnect("web", h, grace=0.05)
    p.close()
    await asyncio.sleep(0.1)
    assert seen == [("web", True)]  # al apagar no salen avisos aplazados


def test_a_broken_listener_never_breaks_the_connection(caplog):
    p = DevicePresence()

    def boom(*_args):
        raise RuntimeError("secreto")

    p.on_change = boom
    with caplog.at_level(logging.WARNING):
        assert p.connect("tv", object()) is True
    assert p.connected_since("tv") is not None
    assert "RuntimeError" in caplog.text and "secreto" not in caplog.text


def test_client_registry_counts_sessions_as_connections():
    p = DevicePresence()
    seen = _recorder(p)
    registry = ClientRegistry(presence=p)
    s1, s2 = object(), object()
    registry.register("tv", s1)
    registry.register("tv", s1)  # idempotente
    registry.register("tv", s2)
    registry.unregister("tv", s1)
    assert p.connected_since("tv") is not None
    registry.unregister("tv", s2)
    registry.unregister("tv", s2)
    assert seen == [("tv", True), ("tv", False)]
    # Sin presencia (los tests de siempre) sigue igual
    plain = ClientRegistry()
    plain.register("tv", s1)
    plain.unregister("tv", s1)
