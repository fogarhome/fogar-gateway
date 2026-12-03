"""Túnel del WebSocket de Home Assistant por `/ws/ha` (#462, I2)."""


class MessageTooLarge(Exception):
    """El mensaje reensamblado supera `HA_WS_MAX_MESSAGE_BYTES`."""


class Reassembler:
    """Une los `ha_ws_part` de un mensaje; el tope cuenta bytes UTF-8 acumulados."""

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._parts: list[str] = []
        self._size = 0

    @property
    def pending(self) -> bool:
        return bool(self._parts)

    def discard(self) -> None:
        self._parts = []
        self._size = 0

    def feed_part(self, data: str, last: bool) -> str | None:
        self._size += len(data.encode())
        if self._size > self._max_bytes:
            self.discard()
            raise MessageTooLarge
        self._parts.append(data)
        if not last:
            return None
        text = "".join(self._parts)
        self.discard()
        return text
