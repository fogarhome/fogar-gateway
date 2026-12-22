"""El audio del TTS llega al cliente a ritmo de reproducción (7e, #224).

Solo se mira lo que recibe el cliente. 12 trozos de 100 ms = 1,2 s de audio; el adelanto
se reduce a 0,2 s para que cada test dure poco. Las tolerancias dejan margen para la CI.
"""

import asyncio
import json
import time

import pytest

from fogar_gateway.core.config import settings
from tests.integration.harness.conftest import (
    assert_turns_paired,
    audio,
    cancelled,
    of_type,
    turn_ended,
)

LEAD = 0.2
CHUNKS = 12
BYTES_PER_S = 48000


@pytest.fixture
def paced(harness, home_notify_device, monkeypatch):
    # 5.0 PR 2c.3: el audio de un push solo suena en el dispositivo de avisos (aquí, el cliente).
    monkeypatch.setattr(settings, "AUDIO_LEAD_S", LEAD)
    harness.tts.chunk = b"\x01\x00" * 2400  # 100 ms
    harness.tts.chunks_per_reply = CHUNKS
    return harness


def stamp_frames(arrivals):
    """Predicado de `collect` que apunta cuándo llegó cada frame de audio."""

    def until(msgs):
        now = time.monotonic()
        while len(arrivals) < len(audio(msgs)):
            arrivals.append(now)
        return turn_ended(msgs) and len(arrivals) >= CHUNKS

    return until


async def test_audio_arrives_at_playback_pace(paced):
    client = await paced.connect(output_mode=("text", "audio"))
    await client.send({"type": "send", "text": "hola"})
    arrivals: list[float] = []
    msgs = await client.collect(stamp_frames(arrivals))

    sizes = [len(f) - 3 for f in audio(msgs)]
    played = 0
    for t, size in zip(arrivals, sizes, strict=True):
        played += size
        ahead = played / BYTES_PER_S - (t - arrivals[0])
        assert ahead <= LEAD + 0.1 + 0.15  # adelanto + un frame + margen de CI
    assert arrivals[-1] - arrivals[0] >= 0.75
    assert_turns_paired(msgs)


async def test_text_does_not_wait_behind_audio(paced):
    client = await paced.connect(output_mode=("text", "audio"))
    await client.send({"type": "send", "text": "hola"})
    msgs = await client.collect(lambda m: turn_ended(m) and len(audio(m)) >= CHUNKS)

    pos = {id(m): i for i, m in enumerate(msgs)}
    tokens = of_type(msgs, "token")
    frames = [m for m in msgs if isinstance(m, bytes)]
    assert pos[id(tokens[-1])] < pos[id(frames[-1])]
    assert pos[id(tokens[0])] < pos[id(frames[2])]


async def test_pacing_disabled_sends_audio_at_once(paced, monkeypatch):
    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    client = await paced.connect(output_mode=("text", "audio"))
    await client.send({"type": "send", "text": "hola"})
    arrivals: list[float] = []
    msgs = await client.collect(stamp_frames(arrivals))

    assert len(audio(msgs)) == CHUNKS
    assert arrivals[-1] - arrivals[0] < 0.3


async def test_long_push_audio_is_not_cut(paced, monkeypatch):
    monkeypatch.setattr(settings, "PUSH_TTS_DRAIN_TIMEOUT_S", 0.4)
    client = await paced.connect(output_mode=("text", "audio"))
    await paced.push("aviso largo")
    msgs = await client.collect(lambda m: turn_ended(m) and len(audio(m)) >= CHUNKS)
    await client.collect(timeout=0.5)  # un segundo turn_end sobrante saltaría aquí

    assert len(audio(msgs)) == CHUNKS
    assert len(of_type(msgs, "turn_end")) == 1
    last_frame = max(i for i, m in enumerate(msgs) if isinstance(m, bytes))
    end = next(i for i, m in enumerate(msgs) if isinstance(m, dict) and m["type"] == "turn_end")
    assert end > last_frame
    assert_turns_paired(msgs)


async def test_push_waits_for_the_reply_being_spoken(paced):
    client = await paced.connect(output_mode=("text", "audio"))
    await client.send({"type": "send", "text": "hola"})
    await client.collect(lambda m: len(audio(m)) >= 1)
    await paced.push("aviso")
    msgs = await client.collect(lambda m: len(of_type(m, "turn_end")) >= 2)

    def index(kind):
        return [i for i, m in enumerate(msgs) if isinstance(m, dict) and m["type"] == kind]

    first_end, push_start = index("turn_end")[0], index("turn_start")[1]
    assert first_end < push_start
    push_seq = of_type(msgs, "turn_start")[1]["turn_seq"]
    push_frames = [i for i, m in enumerate(msgs) if isinstance(m, bytes) and int.from_bytes(m[1:3], "big") == push_seq]
    assert push_frames and min(push_frames) > first_end
    assert_turns_paired(msgs)


async def test_speaking_cuts_a_push_being_spoken(paced):
    client = await paced.connect(output_mode=("text", "audio"))
    await paced.push("aviso largo")
    await client.collect(lambda m: len(audio(m)) >= 1)
    await client.send({"type": "send", "text": "hola"})
    msgs = await client.collect(lambda m: len(of_type(m, "turn_end")) >= 2)
    await client.collect(timeout=0.3)  # un turn_end sobrante del push saltaría aquí

    push, normal = of_type(msgs, "turn_start")
    push_end = [m for m in of_type(msgs, "turn_end") if m["turn_id"] == push["turn_id"]]
    assert len(push_end) == 1
    pos = {id(m): i for i, m in enumerate(msgs)}
    assert pos[id(push_end[0])] < pos[id(normal)]
    late = [
        m for m in msgs[pos[id(push_end[0])]:]
        if isinstance(m, bytes) and int.from_bytes(m[1:3], "big") == push["turn_seq"]
    ]
    assert not late
    assert "".join(t["text"] for t in of_type(msgs, "token") if t["turn_id"] == normal["turn_id"]) == "reply-hola"
    assert not of_type(msgs, "error")
    assert_turns_paired(msgs)


async def _wait_for_push_closed(paced, counted):
    """Wait until the gateway has opened the push turn (`counted`: the conversation ids of
    `ConversationService.note_turn`, called once when a channel turn opens with someone to see
    it: the user turn, then the push) and the channel has closed it (no open channel turn)."""
    channel = paced.app.state.channel_hub.channel_for(paced.session_key())
    async with asyncio.timeout(5):
        while len(counted) < 2 or channel.current_turn is not None:
            await asyncio.sleep(0.01)


def _tokens(msgs, turn_id):
    return "".join(t["text"] for t in of_type(msgs, "token") if t["turn_id"] == turn_id)


def _seq_audio(msgs, seq):
    return [m for m in msgs if isinstance(m, bytes) and int.from_bytes(m[1:3], "big") == seq]


async def test_a_queued_push_survives_a_new_send(paced, monkeypatch):
    """I-1: un push en cola tras la respuesta que suena sobrevive a un `send` nuevo que
    interrumpe (5.0 PR 2b: sin `interrupt` el `send` no corta nada). 5.0 (decisión 1): el canal
    ya cerró el push cuando llega el `send`, así que la sesión lo pinta en el orden del canal,
    entero y detrás de su respuesta cortada, antes de la siguiente. Cortar deja atrás el audio
    de todo turno anterior: el push llega con su texto, sin voz."""
    counted: list[str] = []
    conversations = paced.app.state.conversations
    real_note_turn = conversations.note_turn

    async def note_turn(conversation_id):
        counted.append(conversation_id)
        await real_note_turn(conversation_id)

    monkeypatch.setattr(conversations, "note_turn", note_turn)
    # The first reply must still be playing when the `send` arrives, however slow the runner:
    # 30 s of audio cannot run out in the window (a 1.2 s reply did, on CI).
    paced.tts.chunks_per_reply = 300
    client = await paced.connect(output_mode=("text", "audio"))
    await client.send({"type": "send", "text": "hola"})
    await client.collect(lambda m: len(audio(m)) >= 1)
    paced.tts.chunks_per_reply = CHUNKS  # the reply to `otra` is short: the test waits for it
    await paced.push("aviso")
    await _wait_for_push_closed(paced, counted)  # the push is in, closed, behind the reply
    await client.send({"type": "send", "text": "otra", "interrupt": True})
    msgs = await client.collect(lambda m: len(of_type(m, "turn_end")) >= 3)
    await client.collect(timeout=0.3)

    starts = of_type(msgs, "turn_start")
    assert len(starts) == 3
    first, push, second = starts
    assert push["origin"] == "push"
    assert _tokens(msgs, second["turn_id"]) == "reply-otra"
    assert _tokens(msgs, push["turn_id"]) == "aviso"
    pos = {id(m): i for i, m in enumerate(msgs)}
    push_end = next(m for m in of_type(msgs, "turn_end") if m["turn_id"] == push["turn_id"])
    assert pos[id(push_end)] < pos[id(second)]
    first_end = next(m for m in of_type(msgs, "turn_end") if m["turn_id"] == first["turn_id"])
    assert first_end["reason"] == "interrupted"
    assert not _seq_audio(msgs, push["turn_seq"])  # sin voz: el `send` lo dejó atrás
    assert _seq_audio(msgs, second["turn_seq"])  # la respuesta nueva sí suena
    assert_turns_paired(msgs)


async def test_slow_reader_with_keepalive_gets_the_whole_reply(paced):
    """Criterio 1: un cliente que reproduce a 1× con keepalive corto no se desconecta."""
    client = await paced.connect(
        output_mode=("text", "audio"), ping_interval=0.3, ping_timeout=0.3
    )
    await client.send({"type": "send", "text": "hola"})
    received: list = []
    async with asyncio.timeout(5):
        while not turn_ended(received):
            raw = await client.ws.recv()
            if isinstance(raw, bytes):
                received.append(raw)
                await asyncio.sleep((len(raw) - 3) / BYTES_PER_S)  # lo «reproduce»
            else:
                received.append(json.loads(raw))
    assert len(b"".join(f[3:] for f in audio(received))) == CHUNKS * 4800
    assert_turns_paired(received)


async def _audio_client(paced):
    return await paced.connect(output_mode=("text", "audio"))


async def test_cancel_during_paced_audio_stops_it_soon(paced):
    """Criterio 5: tras un corte (`cancel`; 5.0, #406: hablar ya no corta) llega como mucho
    el adelanto ya en camino."""
    client = await _audio_client(paced)
    await client.send({"type": "send", "text": "hola"})
    await client.collect(lambda m: len(audio(m)) >= 1)
    before = len(client.messages)
    await client.send({"type": "cancel"})
    msgs = await client.collect(lambda m: bool(cancelled(m)))
    await client.collect(timeout=0.3)

    (turn,) = of_type(msgs, "turn_start")
    late = _seq_audio(msgs[before:], turn["turn_seq"])
    assert sum(len(f) - 3 for f in late) <= (LEAD + 0.1 + 0.3) * BYTES_PER_S
    ends = of_type(msgs, "turn_end")
    assert ends == [{"type": "turn_end", "turn_id": turn["turn_id"], "reason": "cancelled"}]
    assert of_type(msgs, "interrupted") == []  # M19: ya no existe


async def test_cancel_cuts_a_push_being_spoken(paced):
    """Criterio 9: un `cancel` corta el push que suena: un turn_end `cancelled` con su id."""
    client = await _audio_client(paced)
    await paced.push("aviso largo")
    await client.collect(lambda m: len(audio(m)) >= 1)
    await client.send({"type": "cancel"})
    msgs = await client.collect(lambda m: bool(cancelled(m)))
    await client.collect(timeout=0.3)

    (push,) = of_type(msgs, "turn_start")
    assert push["origin"] == "push"
    ends = of_type(msgs, "turn_end")
    assert ends == [{"type": "turn_end", "turn_id": push["turn_id"], "reason": "cancelled"}]
    end_at = msgs.index(ends[0])
    assert not _seq_audio(msgs[end_at:], push["turn_seq"])
    assert_turns_paired(msgs)
