"""`/events` por aparato (5.0, #412): un adaptador por canal visible, ids que siempre suben,
reanudar o `resync`, y la entrega de avisos de la 2c intacta. Canales reales en un hub (como en
`test_channel_notify`), sin HTTP: la ruta se prueba en `tests/integration/test_events_route.py`.
"""

import asyncio
import json

import pytest

from fogar_gateway.models.schemas import Client, ClientConfig
from fogar_gateway.services import events as ev
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversations import ConversationIndex
from tests.unit import test_channel_notify as notify
from tests.unit.test_channel_notify import HOME, OTHER, PRIVATE, assert_pairs, push, settle, texts

hub = notify.hub  # las fixtures de test_channel_notify (canales reales en un hub)
session = notify.session


def _client(client_id="tablet", user_id=None, home_id="home") -> Client:
    return Client(id=client_id, key_hash="k", is_active=True, user_id=user_id, home_id=home_id)


def _events(device: ev.DeviceEvents) -> list[tuple[int, dict]]:
    out = []
    for _, line in device._buffer:
        head, data = line.split("\n")[:2]
        out.append((int(head.removeprefix("id: ")), json.loads(data.removeprefix("data: "))))
    return out


def _kinds(device) -> list[tuple]:
    return [
        (e["type"], e.get("conversation"), e.get("text") or e.get("origin") or e.get("reason"))
        for _, e in _events(device)
    ]


@pytest.fixture
def events(hub: ChannelHub):
    return ev.EventHub(hub)


async def test_a_push_reaches_the_device_with_ids_that_always_grow(hub, events):
    device = events.open(_client(), ClientConfig())
    await push(hub, HOME, "hola", "!")
    assert _kinds(device) == [
        ("turn_start", "conv-home", "push"),
        ("token", "conv-home", "hola"),
        ("token", "conv-home", "!"),
        ("turn_end", "conv-home", "done"),
    ]
    ids = [i for i, _ in _events(device)]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    start, end = _events(device)[0][1], _events(device)[-1][1]
    assert start["turn_id"] == end["turn_id"] and start["by"] is None


async def test_one_stream_sees_every_visible_conversation_and_new_channels(hub, events):
    device = events.open(_client(), ClientConfig())
    await push(hub, HOME, "uno")  # el canal nace después de abrir /events
    await push(hub, OTHER, "dos")
    assert [t for _, c, t in _kinds(device) if c] == ["push", "uno", "done", "push", "dos", "done"]
    assert {c for _, c, _ in _kinds(device)} == {"conv-home", "conv-other"}


async def test_private_push_never_reaches_a_home_device_nor_another_person(hub, events):
    tablet = events.open(_client("tablet"), ClientConfig())
    luis = events.open(_client("luis-phone", user_id="luis"), ClientConfig())
    ana = events.open(_client("ana-phone", user_id="ana"), ClientConfig())
    await push(hub, PRIVATE, "secreto")
    assert _kinds(tablet) == [] and _kinds(luis) == []
    assert ("token", "conv-private", "secreto") in _kinds(ana)


async def test_joining_mid_turn_gets_its_start_and_the_text_so_far(hub, events):
    channel = await push(hub, HOME, "a medias", end=False)
    device = events.open(_client(), ClientConfig())
    assert _kinds(device) == [("turn_start", "conv-home", "push"), ("token", "conv-home", "a medias")]
    channel.enqueue_push("chat", {"sessionKey": HOME.session_key, "state": "final"})  # su `final` cierra el push
    channel.enqueue_push("turn_end", HOME.session_key)
    await channel.push_idle()
    assert _kinds(device)[-1] == ("turn_end", "conv-home", "done")


async def test_push_disabled_or_agent_not_allowed_gets_nothing(hub, events):
    off = events.open(_client("off"), ClientConfig(push_enabled=False))
    other_agent = events.open(_client("x"), ClientConfig(allowed_agents=["otro"]))
    await push(hub, HOME, "aviso")
    assert _kinds(off) == [] and _kinds(other_agent) == []


async def test_resume_replays_what_was_missed_and_a_gap_is_a_resync(hub, events, monkeypatch):
    monkeypatch.setattr(ev, "BUFFER_MAX", 4)
    device = events.open(_client(), ClientConfig())
    await push(hub, HOME, "uno")  # 3 eventos
    first = _events(device)[0][0]
    assert len(device.replay(first)) == 2
    assert device.replay(ev.current_id()) == []
    assert device.replay(ev.current_id() + 10) is None  # de otro proceso
    await push(hub, HOME, "dos")  # el búfer (4) ya no tiene el primero
    assert device.replay(first - 1) is None
    assert device.replay(_events(device)[0][0]) is not None


async def test_a_text_only_notify_device_still_gets_its_push_with_a_web_open(session, hub, events):
    # 2c sin cambios: un /events adjunto (una web abierta) no cuenta como «alguien lo ve».
    reader, reader_ws = session("reader", OTHER, output_mode=("text",))
    hub.notify[HOME.id] = "reader"
    web = events.open(_client("web", user_id="sito"), ClientConfig())
    await push(hub, HOME, "recordatorio")
    await settle(reader)
    assert texts(reader_ws) == ["recordatorio"]
    assert_pairs(reader_ws)
    assert ("token", "conv-home", "recordatorio") in _kinds(web)


async def test_closing_lets_go_of_the_channels(hub, events):
    device = events.open(_client(), ClientConfig())
    await push(hub, HOME, "uno")
    channel = hub.get(HOME.session_key)
    assert channel is not None and channel.subscribers()
    listener = device.listen()
    events.close_device("tablet")
    assert hub.get(HOME.session_key) is None  # sin nadie: el canal se suelta
    assert listener.queue.get_nowait() is None  # el stream termina
    assert events.device("tablet") is None


async def test_a_slow_reader_is_cut_and_resumes_from_the_buffer(hub, events, monkeypatch):
    monkeypatch.setattr(ev, "QUEUE_MAX", 2)
    device = events.open(_client(), ClientConfig())
    listener = device.listen()
    await push(hub, HOME, "uno", "dos", "tres")
    assert listener.overflowed
    items = []
    while not listener.queue.empty():
        items.append(listener.queue.get_nowait())
    assert items[-1] is None  # el centinela: el stream termina
    assert len(_events(device)) == 5  # el búfer lo tiene todo


async def test_a_device_restricted_to_another_agent_never_aborts_a_push(session, hub, events):
    # Revisión 5b: sin el adaptador pasivo, «ningún adjunto permite el agente» (C-r7-1)
    # abortaría el aviso en OpenClaw aunque el dispositivo de avisos pudiera recibirlo.
    restricted = events.open(_client("tablet"), ClientConfig(allowed_agents=["otro"]))
    reader, reader_ws = session("reader", OTHER, output_mode=("text",))
    hub.notify[HOME.id] = "reader"
    await push(hub, HOME, "aviso")
    await settle(reader)
    hub.orchestrator.abort_run.assert_not_awaited()
    assert texts(reader_ws) == ["aviso"]
    assert _kinds(restricted) == []
    channel = hub.get(HOME.session_key)
    assert channel is None or restricted.adapter_for(channel) is None  # ni se adjunta


async def test_live_state_mid_turn_and_as_of(hub, events):
    device = events.open(_client(), ClientConfig())
    channel = await push(hub, HOME, "lleva esto", end=False)
    start_id = _events(device)[0][0]
    turn = channel.current_turn
    assert turn is not None and turn.text == "lleva esto"
    assert ev.current_id() >= start_id  # as_of incluye el turn_start


async def test_a_notify_device_with_audio_hears_the_push(hub, monkeypatch):
    # 5c: /events?audio=1 en el dispositivo de avisos: el aviso suena allí (eventos `audio`,
    # sin id), y su turn_end sale detrás del audio.
    from fogar_gateway.core.config import settings
    from tests.fakes.speech import FakeTts

    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    tts = FakeTts()
    events = ev.EventHub(hub, tts=lambda: tts)
    hub.sessions_of = events.sessions_of
    speaker = events.open(_client("speaker"), ClientConfig(), audio=True)
    listener = speaker.listen()
    hub.notify[HOME.id] = "speaker"
    await push(hub, HOME, "suena")
    for _ in range(50):  # el TTS termina en su tarea
        if _kinds(speaker)[-1][0] == "turn_end":
            break
        await asyncio.sleep(0.01)
    lines = []
    while not listener.queue.empty():
        lines.append(listener.queue.get_nowait()[1])
    types = [json.loads(line.split("data: ", 1)[1])["type"] for line in lines]
    assert "audio" in types and types.index("audio") < types.index("turn_end")
    assert tts.streams[0].text == ["suena"]
    assert all(t != "audio" for _, t, _ in _kinds(speaker))  # el audio no entra en el búfer


async def test_an_announcement_sounds_on_events_and_the_fourth_pending_waits_outside(hub, monkeypatch):
    # `/say` en un aparato con /events?audio=1 (la tele): su par sin conversación, con su voz delante
    # del turn_end; como en el WebSocket, tres pendientes como mucho.
    from fogar_gateway.core.config import settings
    from tests.fakes.speech import FakeTts

    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    tts = FakeTts()
    speaker = ev.EventHub(hub).open(_client("speaker"), ClientConfig(), audio=True)
    listener = speaker.listen()
    assert [speaker.announce(f"frase {n}", tts) for n in range(4)] == [True, True, True, False]
    for _ in range(50):
        if [t for _, t, _ in _kinds(speaker)].count("turn_end") == 3:
            break
        await asyncio.sleep(0.01)
    events = []
    while not listener.queue.empty():
        events.append(json.loads(listener.queue.get_nowait()[1].split("data: ", 1)[1]))
    first = [e for e in events if e["turn_id"] == events[0]["turn_id"]]
    assert first[0] == {"type": "turn_start", "turn_id": first[0]["turn_id"], "conversation": None,
                        "origin": "push", "by": None}
    assert first[1]["type"] == "token" and first[1]["text"] == "frase 0"
    assert {e["type"] for e in first[2:-1]} == {"audio"}
    assert first[-1]["type"] == "turn_end" and first[-1]["reason"] == "done"
    # De una en una: ninguna suena encima de la anterior
    audio = [e["turn_id"] for e in events if e["type"] == "audio"]
    assert [t for i, t in enumerate(audio) if i == 0 or audio[i - 1] != t] == list(dict.fromkeys(audio))
    assert speaker.announce("ya cabe", tts)


async def test_only_a_live_audio_stream_takes_announcements(hub, monkeypatch):
    events = ev.EventHub(hub)
    speaker = events.open(_client("speaker"), ClientConfig(), audio=True)
    assert not speaker.speaks_announcements  # aún sin stream
    listener = speaker.listen()
    assert speaker.speaks_announcements
    speaker.unlisten(listener)
    assert speaker.speaks_announcements  # la reapertura normal de cada 25 s
    monkeypatch.setattr(ev, "EVENTS_GRACE_S", 0.0)
    assert not speaker.speaks_announcements  # se fue, aunque siga vivo para reanudar
    events.open(_client("speaker"), ClientConfig(), audio=False)
    speaker.listen()
    assert not speaker.speaks_announcements


def _drain(listener) -> list[dict]:
    out = []
    while not listener.queue.empty():
        item = listener.queue.get_nowait()
        if item is not None:
            out.append(json.loads(item[1].split("data: ", 1)[1]))
    return out


async def test_audio_said_while_its_stream_reopens_arrives_after_the_reopen(hub, monkeypatch):
    # EF2: the stream is reopened every STREAM_MAX_S; the audio of that gap waits for it.
    from fogar_gateway.core.config import settings
    from tests.fakes.speech import FakeTts

    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    speaker = ev.EventHub(hub).open(_client("speaker"), ClientConfig(), audio=True)
    speaker.unlisten(speaker.listen())  # the gap: no stream open
    assert speaker.announce("en el hueco", FakeTts())
    await asyncio.sleep(0.2)  # its audio is ready, held
    assert [k for k, _, _ in _kinds(speaker)] == ["turn_start", "token"]
    back = speaker.listen()  # the reopen
    for _ in range(50):
        if "turn_end" in [k for k, _, _ in _kinds(speaker)]:
            break
        await asyncio.sleep(0.01)
    got = [e["type"] for e in _drain(back)]
    assert got == ["audio", "turn_end"]  # turn_start/token come by the replay; the audio, live


async def test_audio_is_not_held_for_a_device_that_does_not_come_back(hub, monkeypatch):
    from fogar_gateway.core.config import settings
    from tests.fakes.speech import FakeTts

    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    monkeypatch.setattr(ev, "AUDIO_HOLD_S", 0.3)
    speaker = ev.EventHub(hub).open(_client("speaker"), ClientConfig(), audio=True)
    speaker.unlisten(speaker.listen())
    start = asyncio.get_running_loop().time()
    assert speaker.announce("nadie", FakeTts())
    for _ in range(200):
        if "turn_end" in [k for k, _, _ in _kinds(speaker)]:
            break
        await asyncio.sleep(0.01)
    took = asyncio.get_running_loop().time() - start
    assert [k for k, _, _ in _kinds(speaker)] == ["turn_start", "token", "turn_end"]
    assert 0.2 < took < 1.0  # waited for it, but only AUDIO_HOLD_S
    # Closing the device frees a held one at once
    monkeypatch.setattr(ev, "AUDIO_HOLD_S", 30.0)
    other = ev.EventHub(hub).open(_client("other"), ClientConfig(), audio=True)
    other.unlisten(other.listen())
    held = asyncio.create_task(other.wait_listened())
    await asyncio.sleep(0.05)
    assert not held.done()
    other.close()
    await asyncio.wait_for(held, 1)


async def test_events_without_audio_never_takes_the_push_from_its_websocket(session, hub):
    # Revisión 5c: el mismo aparato con /events sin audio en HOME y su WebSocket en OTHER: el
    # aviso suena en el WebSocket (como invitado), no se lo queda el /events mudo.
    tv_ws_tts = notify._tts()[0]
    tv, tv_ws = session("tv", OTHER, output_mode=("text", "audio"), tts=tv_ws_tts)
    events = ev.EventHub(hub)
    hub.sessions_of = lambda cid: [b.turns for b in hub.registry.for_client(cid)] + events.sessions_of(cid)
    events.open(_client("tv"), ClientConfig())  # sin audio
    hub.notify[HOME.id] = "tv"
    await push(hub, HOME, "suena")
    await settle(tv)
    tv_ws_tts.connect.assert_awaited_once()
    assert texts(tv_ws) == ["suena"]


async def test_steps_arrive_as_turn_step_with_what_the_call_did(hub, events):
    """5.9: each tool is a numbered step; its end carries a duration; a device that opens its
    stream mid-turn gets the steps so far right after its `turn_start`. 5.10: the step shows the
    call (detail, input, output), like the reply itself, whatever `tool_calls_enabled` says."""
    device = events.open(_client(), ClientConfig())  # tool_calls_enabled: off
    channel = await push(hub, HOME, end=False)
    tool = {"name": "exec", "toolCallId": "tc-1", "args": {"command": "gh pr list --secret"}}
    channel.enqueue_push("tool", {**tool, "phase": "start"})
    channel.enqueue_push("tool", {**tool, "phase": "start"})  # repeated: one step
    channel.enqueue_push("tool", {"name": "exec", "toolCallId": "tc-1", "phase": "result",
                                  "isError": True, "result": {"content": [{"type": "text", "text": "secret"}]}})
    await channel.push_idle()
    steps = [e for _, e in _events(device) if e["type"] == "turn_step"]
    assert [(e["step"], e["name"], e["state"]) for e in steps] == [(1, "exec", "running"), (1, "exec", "failed")]
    assert steps[0]["ms"] is None and isinstance(steps[1]["ms"], int)
    assert all(e["conversation"] == "conv-home" for e in steps)
    assert (steps[0]["detail"], steps[0]["input"], steps[0]["output"]) == ("gh pr list --secret",) * 2 + (None,)
    assert steps[1]["output"] == "secret"
    assert not any(e["type"] == "tool_call" for _, e in _events(device))
    late = events.open(_client("late"), ClientConfig())
    kinds = [(e["type"], e.get("state")) for _, e in _events(late)]
    assert kinds[kinds.index(("turn_start", None)) + 1] == ("turn_step", "failed")


async def test_turn_end_carries_the_reply_history_id(hub, events):
    """#465: el id de la respuesta en el historial (el que acepta `/speech`) va en `turn_end`."""
    device = events.open(_client(), ClientConfig())
    channel = await push(hub, HOME, end=False)
    channel.enqueue_push("chat", {"sessionKey": HOME.session_key, "state": "final"})  # cron: sin texto
    reply = {"role": "assistant", "content": [{"type": "text", "text": "aviso"}]}
    channel.take_session_message({"sessionKey": HOME.session_key, "messageId": "c-1", "message": reply})
    await channel.push_idle()
    end = _events(device)[-1][1]
    assert end["type"] == "turn_end" and end["message_id"] == "c-1"


async def test_a_tool_call_says_using_it_with_only_its_name(hub, events):
    """A client of /events (the panel) sees which tool the agent is using, as `turn_progress`:
    only the name, never the arguments; when it ends, back to `thinking`."""
    device = events.open(_client(), ClientConfig())  # tool_calls_enabled: off
    channel = await push(hub, HOME, end=False)
    tool = {"name": "exec", "toolCallId": "tc-1", "args": {"command": "gh pr list --secret"}}
    channel.enqueue_push("tool", {**tool, "phase": "start"})
    channel.enqueue_push("tool", {**tool, "phase": "start"})  # repeated: said once
    channel.enqueue_push("tool", {"name": "exec", "toolCallId": "tc-1", "phase": "result", "result": {}})
    await channel.push_idle()
    progress = [e for _, e in _events(device) if e["type"] == "turn_progress"]
    assert [(p["phase"], p["tool"]) for p in progress] == [("tool", "exec"), ("thinking", None)]
    assert all(p["conversation"] == "conv-home" for p in progress)
    assert "secret" not in json.dumps(progress)  # the progress line: the name only
    assert not any(e["type"] == "tool_call" for _, e in _events(device))


async def test_tell_person_reaches_only_that_persons_own_devices(hub, events):
    """G2: what the gateway learned of someone's vocabulary goes to their devices with /events,
    with an id and in the buffer, and to nobody else (not the household's, not another person's)."""
    phone = events.open(_client("ana-phone", user_id="ana"), ClientConfig())
    laptop = events.open(_client("ana-laptop", user_id="ana"), ClientConfig())
    luis = events.open(_client("luis-phone", user_id="luis"), ClientConfig())
    tablet = events.open(_client("tablet"), ClientConfig())
    elsewhere = events.open(_client("ana-away", user_id="ana", home_id="elsewhere"), ClientConfig())
    learned = [{"kind": "term", "id": 3, "term": "main"}]
    news = {"type": "vocabulary_learned", "learned": learned, "retired": []}
    events.tell_person("home", "ana", news)
    for device in (phone, laptop):
        [(event_id, got)] = _events(device)
        assert got == news and event_id > 0
    # Not another person's, not the household's, not the same person's device of another home.
    assert _events(luis) == [] and _events(tablet) == [] and _events(elsewhere) == []
    events.tell_person("home", "nobody", news)  # a person with no device open: nothing, no error
    events.close_all()
    events.tell_person("home", "ana", news)  # closed devices get nothing


async def test_group_changes_reach_who_may_see_them_coalesced_and_drop_the_cache(
    hub, events, monkeypatch
):
    """5.19: OpenClaw's `sessions.changed` → one `conversation_groups` per burst, no names or
    ids. A catalog change (`groups`) goes to every device; a patch of a Fogar conversation only
    to who sees it; any other patch or reason, nothing. The cached groups are dropped first."""
    monkeypatch.setattr(ev, "GROUPS_COALESCE_S", 0)
    index = ConversationIndex()
    index.replace_all([HOME, PRIVATE])
    forgotten = []
    changes = ev.GroupChanges(events, index, lambda: forgotten.append(True))
    ana = events.open(_client("ana-phone", user_id="ana"), ClientConfig())
    luis = events.open(_client("luis-phone", user_id="luis"), ClientConfig())
    tablet = events.open(_client("tablet"), ClientConfig())

    async def burst(*payloads):
        for payload in payloads:
            changes.on_sessions_changed(payload)
        await asyncio.sleep(0.01)
        got = {name: [e for _, e in _events(d)] for name, d in
               (("ana", ana), ("luis", luis), ("tablet", tablet))}
        for device in (ana, luis, tablet):
            device._buffer.clear()
        return got

    group = {"type": "conversation_groups"}
    # A rename: the catalog event plus one per member session, coalesced into one.
    assert await burst(
        {"reason": "groups"}, {"reason": "groups", "sessionKey": PRIVATE.session_key}
    ) == {"ana": [group], "luis": [group], "tablet": [group]}
    assert forgotten == [True]
    # Ana's private conversation moved: only Ana's device hears it.
    assert await burst({"reason": "patch", "sessionKey": PRIVATE.session_key}) == {
        "ana": [group], "luis": [], "tablet": []
    }
    # Nor does a device limited to other agents, not even for a household one; its person does for
    # their own (they still read it).
    ana.config = tablet.config = ClientConfig(allowed_agents=["otro"])
    assert await burst({"reason": "patch", "sessionKey": HOME.session_key}) == {
        "ana": [], "luis": [group], "tablet": []
    }
    assert await burst({"reason": "patch", "sessionKey": PRIVATE.session_key}) == {
        "ana": [group], "luis": [], "tablet": []
    }
    # Not a Fogar conversation, no key, another reason: nothing, cache kept.
    assert await burst(
        {"reason": "patch", "sessionKey": "agent:main:main"},
        {"reason": "patch"},
        {"reason": "chat.title", "sessionKey": HOME.session_key},
    ) == {"ana": [], "luis": [], "tablet": []}
    assert forgotten == [True] * 4
    changes.on_sessions_changed({"reason": "groups"})
    changes.close()  # shutdown: the pending event is dropped
    await asyncio.sleep(0.01)
    assert _events(tablet) == []
    events.close_all()
