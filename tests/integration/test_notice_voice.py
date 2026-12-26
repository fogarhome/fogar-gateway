"""La voz de los avisos guardados por una sesión de `/ws/stream` real (app entera, TTS falso):
`NoticeSpeaker` sobre `TurnController.announce`. Solo texto sintético."""

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import ClientRecord, HomeRecord, NoticeRecord
from fogar_gateway.services import notice_speaker
from fogar_gateway.services.auth import hash_key
from tests.fakes.speech import FakeTtsStream
from tests.integration.conftest import CLIENT_ID, VALID_KEY
from tests.integration.test_announce import VoiceTts, _handshake, _ready, _until_turn_end

TEXT = "centinela sintético"


@pytest.fixture
def voice(client, monkeypatch):
    monkeypatch.setattr(notice_speaker, "RETRY_S", 0.05)
    tts = VoiceTts()
    client.app.state.speech = SimpleNamespace(stt=client.app.state.speech.stt, tts=tts)
    return SimpleNamespace(client=client, tts=tts)


def due(engine, nid="n1", target=CLIENT_ID, text=TEXT, ago=5, ring=600):
    at = datetime.now(UTC) - timedelta(seconds=ago)
    with Session(engine) as s:
        s.add(NoticeRecord(
            id=nid, home_id="home", target_client_id=target, kind="timer", text=text, due_at=at,
            ring_until=at + timedelta(seconds=ring)))
        s.commit()


def seen_by(engine, nid="n1", wait=3.0):
    deadline = time.monotonic() + wait
    while True:
        with Session(engine) as s:
            row = s.get_one(NoticeRecord, nid)
            if row.seen_at is not None or time.monotonic() > deadline:
                return row.seen_by_client_id
        time.sleep(0.02)


def test_a_missed_notice_is_said_when_the_device_comes_back(voice, db_engine, caplog):
    due(db_engine)
    with caplog.at_level(logging.DEBUG), voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        messages, frames = _until_turn_end(ws)
        assert messages[-1]["reason"] == "done" and frames
        assert seen_by(db_engine) == CLIENT_ID
    assert voice.tts.streams[0].text == [TEXT] and len(voice.tts.streams) == 1
    assert TEXT not in caplog.text


def test_a_new_notice_reaches_the_live_session_and_a_muted_device_still_rings(voice, db_engine):
    with Session(db_engine) as s:
        s.get_one(ClientRecord, CLIENT_ID).push_enabled = False
        s.commit()
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        due(db_engine, text=None)
        automations = voice.client.app.state.automations
        voice.client.portal.call(automations.on_ring, CLIENT_ID)
        _until_turn_end(ws)
        assert seen_by(db_engine) == CLIENT_ID
    assert voice.tts.streams[0].text == ["Ha terminado el temporizador"]


def test_a_cancel_attends_it(voice, db_engine, monkeypatch):
    due(db_engine)

    async def never(self):  # su audio no termina: sigue sonando
        pass

    monkeypatch.setattr(FakeTtsStream, "end", never)
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        while json.loads(ws.receive().get("text") or "{}").get("type") != "turn_start":
            pass
        ws.send_json({"type": "cancel"})
        messages, _ = _until_turn_end(ws)
        assert messages[-1]["type"] == "turn_end"
        assert seen_by(db_engine) == CLIENT_ID


def test_without_voice_it_stays_unseen(voice, db_engine):
    due(db_engine)
    voice.tts.up = False  # `connect` no da stream: solo sale el par, sin audio
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        _, frames = _until_turn_end(ws)
        assert not frames and seen_by(db_engine, wait=0.2) is None
        voice.tts.up = True  # sigue conectado: el reintento lo dice
        while not _until_turn_end(ws)[1]:
            pass
        assert seen_by(db_engine) == CLIENT_ID


def test_nothing_that_is_not_for_this_device_or_is_too_late(voice, db_engine):
    with Session(db_engine) as s:
        s.add(ClientRecord(id="otro", name="otro", key_hash=hash_key("x")))
        s.commit()
        assert s.get_one(HomeRecord, "home").notify_client_id is None
    due(db_engine, "ajeno", target="otro")
    due(db_engine, "caducado", ago=700)
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json({**_handshake(["audio"]), "token": VALID_KEY})
        _ready(ws)
        assert seen_by(db_engine, "ajeno", wait=0.3) is None
        assert seen_by(db_engine, "caducado", wait=0) is None
    assert voice.tts.streams == []


def test_a_voice_cut_midway_stays_unseen_and_is_said_again(voice, db_engine, monkeypatch):
    due(db_engine)
    connect = VoiceTts.connect

    async def cut_first(self, *args, **kwargs):
        stream = await connect(self, *args, **kwargs)
        stream.complete = len(self.streams) > 1  # el primero da audio, pero se corta
        return stream

    monkeypatch.setattr(VoiceTts, "connect", cut_first)
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        assert _until_turn_end(ws)[1] and _until_turn_end(ws)[1]
        assert seen_by(db_engine) == CLIENT_ID
    assert len(voice.tts.streams) == 2


def test_a_timer_set_here_rings_here_when_its_time_comes(voice, db_engine):
    automations = voice.client.app.state.automations
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json(_handshake(["audio"]))
        _ready(ws)
        voice.client.portal.call(partial(
            automations.create, {"kind": "timer", "text": TEXT, "in_s": 1}, home_id="home",
            owner_user_id=None, created_by_user_id=None, client_id=CLIENT_ID, conversation_id=None,
            request_key="k"))
        assert _until_turn_end(ws)[1]
        with Session(db_engine) as s:
            nid = s.exec(select(NoticeRecord.id)).one()
        assert seen_by(db_engine, nid) == CLIENT_ID
    assert [stream.text for stream in voice.tts.streams] == [[TEXT]]


def test_a_device_that_handles_its_notices_says_and_marks_them_itself(voice, db_engine):
    due(db_engine)
    with voice.client.websocket_connect("/ws/stream") as ws:
        ws.send_json({**_handshake(["audio"]), "capabilities": ["speaker", "notices"]})
        _ready(ws)
        due(db_engine, "n2")
        voice.client.portal.call(voice.client.app.state.automations.on_ring, CLIENT_ID)
        assert seen_by(db_engine, wait=0.3) is None and seen_by(db_engine, "n2", wait=0) is None
        assert voice.tts.streams == []
        listed = voice.client.get("/notices", headers={"Authorization": f"Bearer {VALID_KEY}"})
        assert [(n["id"], n["ring"]) for n in listed.json()["notices"]] == [
            ("n1", True), ("n2", True)]
    with voice.client.websocket_connect("/ws/stream") as ws:  # it counts per connection
        ws.send_json({**_handshake(["audio"]), "capabilities": ["speaker"]})
        _ready(ws)
        assert _until_turn_end(ws)[1]
        assert seen_by(db_engine) == CLIENT_ID
