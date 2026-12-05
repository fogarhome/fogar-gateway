"""`read_handshake` con un WebSocket falso: el motivo de `reject` y un modelo distinto."""

import json

import pytest
from pydantic import BaseModel

from fogar_gateway.api.ws_handshake import read_handshake
from fogar_gateway.models.close_codes import Close
from fogar_gateway.models.schemas import PROTOCOL_VERSION


class _Other(BaseModel):
    protocol: int
    token: str
    ha_version: str | None = None


class _WS:
    def __init__(self, text: str) -> None:
        self.text = text
        self.scope: dict = {"state": {}}
        self.closed: list[int] = []

    async def receive_text(self) -> str:
        return self.text

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed.append(code)


async def test_other_model_is_returned():
    ws = _WS(json.dumps({"protocol": PROTOCOL_VERSION, "token": "t", "ha_version": "1"}))
    got = await read_handshake(ws, _Other, reject=lambda r: pytest.fail(r))  # type: ignore[arg-type]
    assert got == _Other(protocol=PROTOCOL_VERSION, token="t", ha_version="1")
    assert ws.closed == []


@pytest.mark.parametrize(
    ("text", "reason", "close"),
    [
        (json.dumps({"protocol": 1, "token": "t"}), "protocol", Close.PROTOCOL_UNSUPPORTED),
        (json.dumps({"protocol": PROTOCOL_VERSION}), "invalid", Close.HANDSHAKE_INVALID),
        ("[1]", "invalid", Close.HANDSHAKE_INVALID),
    ],
)
async def test_reject_reason_and_close(text, reason, close):
    ws = _WS(text)
    reasons: list[str] = []
    got = await read_handshake(ws, _Other, reject=reasons.append)  # type: ignore[arg-type]
    assert got is None
    assert reasons == [reason]
    assert ws.closed == [close.code]


async def test_log_prefix_is_prepended(caplog):
    import logging

    caplog.set_level(logging.WARNING)
    ws = _WS(json.dumps({"protocol": 1, "token": "t"}))
    await read_handshake(ws, _Other, reject=lambda r: None, log_prefix="/ws/ha: ")  # type: ignore[arg-type]
    assert any(r.getMessage().startswith("/ws/ha: Handshake rechazado") for r in caplog.records)
