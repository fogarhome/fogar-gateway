"""`POST /home/devices/{id}/say` (#471): hablar por un aparato del hogar sin pasar por el agente
(el `notify` de Home Assistant). TestClient con la app real, una sesión de `/ws/stream` como
aparato de voz y un TTS falso."""

import json
import logging
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import ClientRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.reconnection import ConnectionState
from fogar_gateway.services.stats import gateway_stats
from tests.fakes.speech import FakeTts
from tests.integration.conftest import CLIENT_ID, VALID_KEY
from tests.integration.test_auth import _add_user

HA_ID = "ha_casa"
HA_KEY = "fgr_ha-announce-key-0123456789"
HA_SCOPES = [
    "conversations:read", "conversations:write", "home:read", "homeassistant:bridge",
    "home:announce",
]
SAY = f"/home/devices/{CLIENT_ID}/say"
HA = {"authorization": f"Bearer {HA_KEY}"}
TEXT = "La lavadora ha terminado"


class VoiceTts(FakeTts):
    """El TTS falso con lo que mira la ruta (`state`) y el health check (`probe`)."""

    def __init__(self, up=True, name="fake", state=ConnectionState.CONNECTED):
        super().__init__(up=up)
        self.name = name
        self.state = state

    async def probe(self):
        return self.up


def _add(db_engine, client_id, key, *, client_type=None, scopes=None, user_id=None, **extra):
    with Session(db_engine) as s:
        s.add(ClientRecord(
            id=client_id, name=client_id, key_hash=hash_key(key), is_active=True,
            client_type=client_type, scopes=json.dumps(scopes or ["conversations:write"]),
            user_id=user_id, **extra,
        ))
        s.commit()


def _edit(db_engine, client_id, **values):
    with Session(db_engine) as s:
        rec = s.get(ClientRecord, client_id)
        for k, v in values.items():
            setattr(rec, k, v)
        s.add(rec)
        s.commit()


@pytest.fixture
def voice(client, db_engine):
    _add(db_engine, HA_ID, HA_KEY, client_type="ha", scopes=HA_SCOPES)
    tts = VoiceTts()
    client.app.state.speech = SimpleNamespace(stt=client.app.state.speech.stt, tts=tts)
    return SimpleNamespace(client=client, tts=tts)


def _handshake(output_mode):
    return {"protocol": 5, "token": VALID_KEY, "input_mode": "text", "output_mode": output_mode}


def _ready(ws):
    msg = ws.receive_json()
    while msg.get("type") != "ready":
        msg = ws.receive_json()
    return msg


def _until_turn_end(ws):
    """Lo que llega hasta el `turn_end`: (JSON, frames binarios)."""
    messages, frames = [], []
    while True:
        raw = ws.receive()
        if raw.get("bytes") is not None:
            frames.append(raw["bytes"])
            continue
        msg = json.loads(raw["text"])
        if msg.get("type") in ("status", "pipeline_event"):
            continue
        messages.append(msg)
        if msg["type"] == "turn_end":
            return messages, frames


def _code(r):
    return r.json()["detail"]["code"]


def test_says_the_text_on_the_voice_session(voice, caplog):
    gateway_stats.reset()
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["text", "audio"]))
        _ready(ws)
        with caplog.at_level(logging.DEBUG):
            r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
        assert r.status_code == 202, r.text
        assert r.json() == {"ok": True}
        messages, frames = _until_turn_end(ws)
    start, token, end = messages
    assert start["type"] == "turn_start"
    assert start["origin"] == "push" and start["conversation"] is None and start["by"] is None
    assert token == {"type": "token", "turn_id": start["turn_id"], "text": TEXT}
    assert end == {"type": "turn_end", "turn_id": start["turn_id"], "reason": "done"}
    # Su audio, con el turn_seq del turn_start en la cabecera, antes del turn_end.
    assert frames and frames[0][0] == 0xA1
    assert int.from_bytes(frames[0][1:3], "big") == start["turn_seq"]
    assert voice.tts.streams[0].text == [TEXT] and voice.tts.streams[0].ended
    assert gateway_stats.snapshot()["announcements"] == {"ok": 1}
    # El texto nunca va a los logs: solo su longitud.
    assert TEXT not in caplog.text
    assert f"text_len={len(TEXT)}" in caplog.text and "outcome=ok" in caplog.text


def test_audio_only_session_gets_no_token(voice):
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        assert voice.client.post(SAY, json={"text": TEXT}, headers=HA).status_code == 202
        messages, frames = _until_turn_end(ws)
    assert [m["type"] for m in messages] == ["turn_start", "turn_end"]
    assert frames


def test_the_machine_may_say_too(voice, admin_headers):
    with voice.client.websocket_connect("/ws/stream") as ws:
        # `notices` is only about saved notices: `/say` still speaks here.
        ws.send_json({**_handshake(["text", "audio"]), "capabilities": ["notices"]})
        _ready(ws)
        assert voice.client.post(SAY, json={"text": TEXT}, headers=admin_headers).status_code == 202
        messages, _ = _until_turn_end(ws)
    assert messages[0]["origin"] == "push"


def test_a_person_says_it_from_their_own_device(voice, db_engine):
    # #617: un dueño (o quien tenga el permiso en su rol), si su aparato lo pidió al entrar
    key = "fgr_movil-key-0123456789"
    _add(db_engine, "movil", key, scopes=["conversations:write", "home:announce"],
         user_id=_add_user(db_engine, "sito", "owner"))
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["text", "audio"]))
        _ready(ws)
        r = voice.client.post(SAY, json={"text": TEXT}, headers={"authorization": f"Bearer {key}"})
        assert r.status_code == 202, r.text
        messages, frames = _until_turn_end(ws)
    assert messages[1]["text"] == TEXT and frames


def test_needs_home_announce(voice, db_engine):
    assert voice.client.post(SAY, json={"text": TEXT}).status_code == 401
    # El propio altavoz (sin el scope) no puede
    r = voice.client.post(SAY, json={"text": TEXT}, headers={"authorization": f"Bearer {VALID_KEY}"})
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert 'scope="home:announce"' in r.headers["www-authenticate"]
    # Guardado en otro tipo de aparato, el tope se lo quita
    _add(db_engine, "tele", "fgr_tele-key-0123456789", client_type="screen", scopes=HA_SCOPES)
    r = voice.client.post(SAY, json={"text": TEXT},
                          headers={"authorization": "Bearer fgr_tele-key-0123456789"})
    assert r.status_code == 403
    # Un aparato `ha` que no lo tiene concedido (p. ej. el de la 5.1) no lo gana solo
    _edit(db_engine, HA_ID, scopes=json.dumps(HA_SCOPES[:-1]))
    assert voice.client.post(SAY, json={"text": TEXT}, headers=HA).status_code == 403


@pytest.mark.parametrize(
    ("body", "field", "error"),
    [
        (b"no es json", "body", "type"),
        (b"[]", "body", "type"),
        (b"{}", "text", "missing"),
        (json.dumps({"text": 3}).encode(), "text", "type"),
        (json.dumps({"text": "   "}).encode(), "text", "empty"),
        (json.dumps({"text": "x" * 1001}).encode(), "text", "range"),
        (json.dumps({"text": "hola", "voice": "otra"}).encode(), "body", "unknown"),
    ],
)
def test_invalid_body(voice, body, field, error):
    r = voice.client.post(SAY, content=body, headers={**HA, "content-type": "application/json"})
    assert r.status_code == 422
    assert r.json() == {"detail": {"code": "invalid_params", "field": field, "error": error}}


def test_device_not_found(voice, db_engine):
    r = voice.client.post("/home/devices/no-existe/say", json={"text": TEXT}, headers=HA)
    assert r.status_code == 404 and _code(r) == "device_not_found"
    r = voice.client.post(f"/home/devices/{'x' * 300}/say", json={"text": TEXT}, headers=HA)
    assert r.status_code == 404 and _code(r) == "device_not_found"
    _edit(db_engine, CLIENT_ID, retired_at=datetime.now(UTC))
    r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 404 and _code(r) == "device_not_found"


def test_a_personal_device_is_not_allowed(voice, db_engine):
    from fogar_gateway.db.models import DEFAULT_HOME_ID, MembershipRecord, UserRecord

    with Session(db_engine) as s:
        user = UserRecord(username="ana", display_name="Ana", password_hash="x")
        s.add(user)
        s.flush()
        s.add(MembershipRecord(user_id=user.id, home_id=DEFAULT_HOME_ID, role="member"))
        s.commit()
        user_id = user.id
    _add(db_engine, "movil_ana", "fgr_movil-key-0123456789", user_id=user_id)
    r = voice.client.post("/home/devices/movil_ana/say", json={"text": TEXT}, headers=HA)
    assert r.status_code == 403 and _code(r) == "device_not_allowed"


def test_push_disabled(voice, db_engine):
    _edit(db_engine, CLIENT_ID, push_enabled=False)
    r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 409 and _code(r) == "push_disabled"


@pytest.mark.parametrize(
    "tts",
    [VoiceTts(name="off"), VoiceTts(up=False, state=ConnectionState.DEGRADED),
     VoiceTts(up=False, state=ConnectionState.RECONNECTING)],
)
def test_tts_off_or_down(voice, tts):
    voice.client.app.state.speech = SimpleNamespace(stt=None, tts=tts)
    r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 503 and _code(r) == "tts_unavailable"


def test_a_reconnecting_tts_that_answers_its_probe_is_tried(voice, monkeypatch):
    """Fuera de CONNECTED se sondea: los proveedores solo salen de RECONNECTING al conectar, así
    que rechazar por el estado lo dejaría así para siempre en una casa callada."""
    voice.tts.state = ConnectionState.RECONNECTING
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["text", "audio"]))
        _ready(ws)
        assert voice.client.post(SAY, json={"text": TEXT}, headers=HA).status_code == 202
        messages, frames = _until_turn_end(ws)
    assert messages[-1]["reason"] == "done" and frames

    class Hangs(VoiceTts):
        async def probe(self):
            import asyncio

            await asyncio.sleep(10)

    from fogar_gateway.api import announce_routes

    monkeypatch.setattr(announce_routes, "PROBE_S", 0.1)
    voice.client.app.state.speech = SimpleNamespace(
        stt=None, tts=Hangs(state=ConnectionState.RECONNECTING)
    )
    r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 503 and _code(r) == "tts_unavailable"


def test_offline_and_without_voice(voice):
    gateway_stats.reset()
    r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 409 and _code(r) == "device_offline"
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["text"]))  # conectado, pero sin voz
        _ready(ws)
        r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
        assert r.status_code == 409 and _code(r) == "device_no_audio"
    r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 409 and _code(r) == "device_offline"
    assert gateway_stats.snapshot()["announcements"] == {"device_offline": 2, "device_no_audio": 1}


def test_too_many_pending_announcements_is_429_busy(voice, monkeypatch):
    from fogar_gateway.api import announce_routes
    from fogar_gateway.services import turns

    gateway_stats.reset()
    # Tope 0: el primer aviso ya no cabe (el tope real, 3, lo prueba `test_channel_notify`).
    monkeypatch.setattr(turns, "MAX_PENDING_ANNOUNCEMENTS", 0)
    monkeypatch.setattr(announce_routes, "MAX_PENDING_ANNOUNCEMENTS", 0)
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["text", "audio"]))
        _ready(ws)
        r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 429 and _code(r) == "busy"
    assert gateway_stats.snapshot()["announcements"] == {"busy": 1}


def test_connected_only_by_events_has_no_voice(voice):
    from fogar_gateway.services import events as ev

    ev.STREAM_MAX_S, old = 1.0, ev.STREAM_MAX_S
    try:
        bearer = {"authorization": f"Bearer {VALID_KEY}"}
        with voice.client.stream("GET", "/events", headers=bearer) as stream:
            lines = stream.iter_lines()
            next(line for line in lines if line.startswith("data: "))
            r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    finally:
        ev.STREAM_MAX_S = old
    assert r.status_code == 409 and _code(r) == "device_no_audio"


def _open_events(voice):
    """Un `/events?audio=1` del aparato, ya cortado (el TestClient no lo deja a medias): dentro del
    margen de su reapertura, como la tele cada 25 s."""
    bearer = {"authorization": f"Bearer {VALID_KEY}"}
    with voice.client.stream("GET", "/events?audio=1", headers=bearer) as stream:
        next(line for line in stream.iter_lines() if line.startswith("data: "))


def _events_types(voice):
    device = voice.client.app.state.events.device(CLIENT_ID)
    for _ in range(100):  # sale en una tarea del gateway
        types = [json.loads(line.split("data: ", 1)[1])["type"] for _, line in device._buffer]
        if "turn_end" in types:
            return types
        time.sleep(0.02)
    raise AssertionError(types)


@pytest.fixture
def short_events(monkeypatch):
    from fogar_gateway.services import events as ev

    monkeypatch.setattr(ev, "STREAM_MAX_S", 0.3)
    # Its stream never comes back here (the TestClient cannot keep it open): the audio is not held.
    monkeypatch.setattr(ev, "AUDIO_HOLD_S", 0.0)
    return ev


def test_a_device_that_hears_by_events_says_it_without_a_voice_session(voice, short_events, caplog):
    # La tele del salón: solo abre /ws/stream cuando alguien le habla.
    _open_events(voice)
    with caplog.at_level(logging.DEBUG):
        r = voice.client.post(SAY, json={"text": TEXT}, headers=HA)
    assert r.status_code == 202, r.text
    assert _events_types(voice) == ["turn_start", "token", "turn_end"]
    assert TEXT not in caplog.text


def test_events_with_audio_goes_before_its_voice_session(voice, short_events, monkeypatch):
    # Por su /ws/stream la tele solo atiende sus propios turnos: un aviso ahí se perdería.
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["text", "audio"]))
        _ready(ws)
        _open_events(voice)
        assert voice.client.post(SAY, json={"text": TEXT}, headers=HA).status_code == 202
        assert "token" in _events_types(voice)
        # Si el stream se fue, su sesión de voz
        monkeypatch.setattr(short_events, "EVENTS_GRACE_S", 0.0)
        assert voice.client.post(SAY, json={"text": "otra"}, headers=HA).status_code == 202
        messages, frames = _until_turn_end(ws)
    assert messages[1]["text"] == "otra" and frames


def test_newest_voice_session_plays_it(voice):
    with voice.client.websocket_connect("/ws/stream") as voiced:
        voiced.send_json(_handshake(["text", "audio"]))
        _ready(voiced)
        with voice.client.websocket_connect("/ws/stream") as text_only:
            text_only.send_json(_handshake(["text"]))
            _ready(text_only)
            # La más reciente no suena: lo dice la anterior, que sí
            assert voice.client.post(SAY, json={"text": TEXT}, headers=HA).status_code == 202
            messages, frames = _until_turn_end(voiced)
    assert messages[0]["origin"] == "push" and frames


def test_losing_the_ha_type_drops_announce(voice, admin_headers):
    r = voice.client.patch(f"/home/devices/{HA_ID}", json={"client_type": "screen"},
                           headers=admin_headers)
    assert r.status_code == 200
    assert "home:announce" not in r.json()["scopes"]
    assert "homeassistant:bridge" not in r.json()["scopes"]
