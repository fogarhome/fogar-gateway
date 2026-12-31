"""Conversation titles (#451): the local rule (C2, C6) and the background task (C1, C3, C5)
of services/conversations.py. The wire side is in tests/unit/test_openclaw_client.py."""

import asyncio
import logging
import time

import pytest

from fogar_gateway.services.conversations import (
    TITLE_MAX_CHARS,
    ConversationTitler,
    TitleCache,
    fallback_title,
    session_title,
)
from fogar_gateway.services.openclaw.client import OrchestratorRequestError

KEY = "agent:main:fogar-abc"


@pytest.mark.parametrize(("text", "title"), [
    ("turn off the lights. And then the fan", "Turn off the lights"),
    ("what is the weather today? I am going out", "What is the weather today?"),
    ("  hello there  ", "Hello there"),
    ("first line\nsecond line", "First line"),
    ("\n\n  after blank lines. More", "After blank lines"),
    ("¿qué hora es? y la fecha", "¿Qué hora es?"),
    ("¡hola! qué tal", "¡Hola!"),
    ("¿", "¿"),
    ("\u202egnirts\u200b desrever\x00", "Gnirts desrever"),  # bidi, zero width and control
    ("tab\tand\u00a0nbsp   spaces", "Tab and nbsp spaces"),
    ("3.5 liters is too much", "3.5 liters is too much"),  # a dot inside a number is no end
    ("x" * 60, "X" * 1 + "x" * 59),
])
def test_fallback_title_is_the_first_sentence(text, title):
    assert fallback_title(text) == title


def test_fallback_title_is_cut_to_60_characters_with_an_ellipsis():
    title = fallback_title("a very long sentence " * 10)
    assert title is not None
    assert len(title) == TITLE_MAX_CHARS and title.endswith("…")
    assert not title.endswith(" …")
    assert len(fallback_title("x" * 61) or "") == TITLE_MAX_CHARS


@pytest.mark.parametrize("text", [
    "/new", "  /model gpt", "/status please", "", "   \n ", "...", "\u200b/new", "\u202e /new",
    "\u2060\n/status",
])
def test_fallback_title_skips_slash_commands_and_empty_messages(text):
    assert fallback_title(text) is None


def test_session_title_reads_the_auto_label():
    assert session_title({"autoLabel": " Luces "}) == "Luces"
    assert session_title({"label": "mine", "autoLabel": "auto"}) == "mine"


class _Orchestrator:
    """OpenClaw as the titler sees it: `sessions.list` rows, the prepared title (or a failure)
    and every `sessions.patch`."""

    def __init__(self, rows=None, prepared="Prepared title", fail_prepare=False, fail_patch=False):
        self.rows = rows or []
        self.prepared = prepared
        self.fail_prepare = fail_prepare
        self.fail_patch = fail_patch
        self.calls: list[tuple[str, dict]] = []

    async def request(self, method, params, timeout=10.0):
        self.calls.append((method, params))
        if method == "sessions.list":
            return {"sessions": self.rows, "hasMore": False}
        if method == "sessions.title.prepare":
            if self.fail_prepare:
                raise OrchestratorRequestError("orchestrator_error", "INVALID_REQUEST")
            return {"title": self.prepared}
        if method == "sessions.patch":
            if self.fail_patch:
                raise OrchestratorRequestError("orchestrator_unavailable")
            return {"ok": True}
        raise AssertionError(method)

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]


class _Tasks:
    """`ChannelHub.spawn` stand-in that keeps the tasks so a test can await them."""

    def __init__(self) -> None:
        self.tasks: list[asyncio.Task] = []

    def __call__(self, coro, name):
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task

    async def drain(self) -> None:
        await asyncio.gather(*self.tasks)


def _titler(orchestrator):
    tasks = _Tasks()
    cache = TitleCache()
    return ConversationTitler(orchestrator, cache, tasks), tasks, cache


async def test_the_prepared_title_is_stored_as_auto_label():
    oc = _Orchestrator()
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "turn off the lights")
    await tasks.drain()
    assert oc.calls[1:] == [
        ("sessions.title.prepare", {"agentId": "main", "message": "turn off the lights"}),
        ("sessions.patch", {"key": KEY, "autoLabel": "Prepared title"}),
    ]


async def test_a_first_message_of_only_files_leaves_the_title_to_the_next_one():
    oc = _Orchestrator()
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "")
    await tasks.drain()
    assert oc.calls == []
    titler.note_message(KEY, "main", "what is in the photo?")
    await tasks.drain()
    assert oc.calls[-1] == ("sessions.patch", {"key": KEY, "autoLabel": "Prepared title"})


async def test_the_model_gets_at_most_1000_characters():
    oc = _Orchestrator()
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "y" * 5000)
    await tasks.drain()
    [(_, params)] = [c for c in oc.calls if c[0] == "sessions.title.prepare"]
    assert len(params["message"]) == 1000


@pytest.mark.parametrize("prepared", [None, "", "   ", 7, "MEDIA:/srv/a.pdf"])
async def test_no_prepared_title_falls_back_to_the_first_sentence(prepared):
    oc = _Orchestrator(prepared=prepared)
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "turn off the lights. And then the fan")
    await tasks.drain()
    assert oc.calls[-1] == ("sessions.patch", {"key": KEY, "autoLabel": "Turn off the lights"})


async def test_a_failed_prepare_falls_back_to_the_first_sentence():
    oc = _Orchestrator(fail_prepare=True)
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "water the plants")
    await tasks.drain()
    assert oc.calls[-1] == ("sessions.patch", {"key": KEY, "autoLabel": "Water the plants"})


async def test_a_long_prepared_title_is_cut():
    oc = _Orchestrator(prepared="word " * 40)
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "hello")
    await tasks.drain()
    title = oc.calls[-1][1]["autoLabel"]
    assert len(title) == TITLE_MAX_CHARS and title.endswith("…")


@pytest.mark.parametrize("field", ["label", "displayName", "autoLabel", "derivedTitle"])
async def test_a_conversation_with_a_title_is_left_alone(field):
    oc = _Orchestrator(rows=[{"key": KEY, field: "Mine"}])
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY.upper(), "main", "hello")  # the key matches whatever its case
    await tasks.drain()
    assert oc.methods() == ["sessions.list"]


async def test_each_conversation_is_titled_once():
    oc = _Orchestrator()
    titler, tasks, _ = _titler(oc)
    for text in ("one", "two", "three"):
        titler.note_message(KEY, "main", text)
    await tasks.drain()
    assert oc.methods().count("sessions.patch") == 1 and len(tasks.tasks) == 1
    # A failed titling is not retried by the next message either.
    bad = _Orchestrator(fail_patch=True)
    titler, tasks, _ = _titler(bad)
    titler.note_message(KEY, "main", "one")
    await tasks.drain()
    titler.note_message(KEY, "main", "two")
    await tasks.drain()
    assert bad.methods().count("sessions.patch") == 1


async def test_a_slash_command_does_not_use_up_the_conversations_turn():
    oc = _Orchestrator(prepared=None)
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "/new")
    titler.note_message(KEY, "main", "   ")
    await tasks.drain()
    assert oc.calls == []  # nothing asked, nothing written
    titler.note_message(KEY, "main", "plan the trip to Rome")
    await tasks.drain()
    assert oc.calls[-1] == ("sessions.patch", {"key": KEY, "autoLabel": "Plan the trip to Rome"})


async def test_the_title_cache_is_refreshed_after_storing_the_title():
    oc = _Orchestrator()
    titler, tasks, cache = _titler(oc)
    await cache.get(oc)
    assert oc.methods() == ["sessions.list"]
    oc.rows.append({"key": KEY, "autoLabel": "Prepared title"})
    titler.note_message(KEY, "main", "hello")
    await tasks.drain()
    assert (await cache.get(oc))[KEY] == "Prepared title"


async def test_a_failure_never_raises_and_never_logs_the_text(caplog):
    caplog.set_level(logging.DEBUG)
    secret = "my-secret-diary-entry"
    for oc in (_Orchestrator(fail_patch=True), _Orchestrator(fail_prepare=True, fail_patch=True)):
        titler, tasks, _ = _titler(oc)
        titler.note_message(KEY, "main", secret)
        await tasks.drain()  # no exception: the task absorbs it
    assert caplog.records and secret not in caplog.text and "diary" not in caplog.text


def test_a_spawn_that_fails_never_raises_either(caplog):
    def boom(coro, name):
        coro.close()
        raise RuntimeError("secret text")

    titler = ConversationTitler(_Orchestrator(), TitleCache(), boom)
    titler.note_message(KEY, "main", "hello")  # no exception
    assert "secret text" not in caplog.text



async def test_a_read_in_flight_when_the_title_is_stored_is_not_kept():
    """Without it a list that began just before the `sessions.patch` would hide the new title
    for the whole cache life (20 s)."""
    started, release = asyncio.Event(), asyncio.Event()

    class OpenClaw:
        reads = 0

        async def request(self, method, params, timeout=10.0):
            OpenClaw.reads += 1
            if OpenClaw.reads == 1:
                started.set()
                await release.wait()
                return {"sessions": [{"key": "k"}], "hasMore": False}  # read before the patch
            return {"sessions": [{"key": "k", "autoLabel": "New"}], "hasMore": False}

    cache = TitleCache()
    old = asyncio.create_task(cache.get(OpenClaw()))
    await started.wait()
    cache.forget()  # the patch landed
    release.set()
    assert await old == {}
    assert await cache.get(OpenClaw()) == {"k": "New"}



@pytest.mark.parametrize("failure", [
    OrchestratorRequestError("orchestrator_unavailable", timed_out=True),
    OrchestratorRequestError("orchestrator_disconnected"),
    RuntimeError("down"),
], ids=["timeout", "disconnected", "other"])
async def test_an_unreadable_title_list_means_unknown_not_untitled(failure):
    """If `sessions.list` fails the conversation may well have a title: writing one would
    overwrite it (C3). Nothing is asked or written, and the next message tries again."""
    oc = _Orchestrator(rows=[{"key": KEY, "label": "Mine"}])
    real_request = oc.request
    down = {"on": True}

    async def request(method, params, timeout=10.0):
        if method == "sessions.list" and down["on"]:
            oc.calls.append((method, params))
            raise failure
        return await real_request(method, params, timeout)

    oc.request = request  # type: ignore[method-assign]
    titler, tasks, cache = _titler(oc)
    titler.note_message(KEY, "main", "first message")
    await tasks.drain()
    assert oc.methods() == ["sessions.list"]  # no prepare, no patch

    down["on"] = False
    cache._failed_at -= 60  # past TITLES_FAILURE_TTL_S
    titler.note_message(KEY, "main", "second message")
    await tasks.drain()
    assert "sessions.patch" not in oc.methods()  # it has a label: left alone once readable

    bare = _Orchestrator(rows=[], prepared=None)
    titler, tasks, cache = _titler(bare)
    cache._failed_at = time.monotonic()  # OpenClaw was unreadable a moment ago
    titler.note_message(KEY, "main", "first message")
    await tasks.drain()
    assert bare.calls == []  # still inside the failure window: unknown, so no title
    cache._failed_at -= 60
    titler.note_message(KEY, "main", "second message")
    await tasks.drain()
    assert bare.calls[-1] == ("sessions.patch", {"key": KEY, "autoLabel": "Second message"})



async def test_a_prepared_title_is_cleaned_too():
    oc = _Orchestrator(prepared="\u202eEvil\u200b title\n\x07with controls")
    titler, tasks, _ = _titler(oc)
    titler.note_message(KEY, "main", "hello")
    await tasks.drain()
    assert oc.calls[-1] == ("sessions.patch", {"key": KEY, "autoLabel": "Evil title with controls"})
