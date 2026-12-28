"""The approval a person reads says where it was asked from: the name of the device that
opened the turn and, if a guest spoke on it, that it was a guest; or that no device was behind it (a
scheduled task, a push). It goes in the `title`/`description` of the check, which the plugin shows
as they are and which reach the chat's approval as its `title`/`summary`."""

from types import SimpleNamespace

import pytest

from fogar_gateway.services.tools.calls import ToolCalls, with_origin
from fogar_gateway.services.tools.catalog import MAX_CHECK_TITLE, CheckResult
from tests.unit.test_ha_agent_tools import CONV, SK, FakeHome, _Env, ent, seen  # noqa: F401

UNLOCK = {"entity_id": "lock.entrada", "action": "unlock"}


def _env(monkeypatch, turn, turn_of=None, run_of=lambda sk, run_id: None) -> _Env:
    env = _Env(monkeypatch, FakeHome(ent("lock.entrada", "Entrada", area="entrada")))
    env.calls = ToolCalls(
        env.catalog, SimpleNamespace(device=lambda cid: None),
        SimpleNamespace(get=lambda sk: CONV if sk == SK else None), turn_of=turn_of or {SK: turn}.get,
        run_of=run_of,
    )
    return env


def _turn(name: str | None, speaker=None):
    return SimpleNamespace(
        id="turno", ended=False, by_client_id="tele", by_name=name, run_id="r1", joined=set(),
        speaker_role=speaker,
    )


async def test_the_approval_says_the_device_that_asked(seen, monkeypatch):  # noqa: F811
    env = _env(monkeypatch, _turn("Tele del salón"))
    result = await env.calls.check(env.plugin_call(UNLOCK, "tc-1"))
    assert result.decision == "approval"
    assert result.title == "Abrir cerradura · Entrada"
    assert result.description == "Desde «Tele del salón» · Entrada · Entrada (lock.entrada)"


async def test_with_no_device_behind_the_turn_it_says_so(seen, monkeypatch):  # noqa: F811
    env = _env(monkeypatch, None)  # a scheduled task, a push: nobody opened a turn
    result = await env.calls.check(env.plugin_call(UNLOCK, "tc-1"))
    assert result.decision == "approval"
    assert result.description.startswith("Sin aparato detrás (una tarea o un aviso) · ")


@pytest.mark.parametrize("speaker", [None, "member"])
async def test_a_run_with_no_open_turn_of_its_own_says_the_device_that_sent_it(seen, monkeypatch, speaker):  # noqa: F811
    """Its turn was cut, or it waits behind a push; not a guest's, its device is still named."""
    run = SimpleNamespace(by_client_id="tele", by_name="Tele del salón", speaker_role=speaker, joined=frozenset())
    env = _env(monkeypatch, None, run_of=lambda sk, run_id: run if run_id == "r1" else None)
    result = await env.calls.check(env.plugin_call(UNLOCK, "tc-1"))
    assert result.decision == "approval"
    assert result.description.startswith("Desde «Tele del salón» · ")


async def test_the_name_comes_from_the_same_reading_as_who_asked(seen, monkeypatch):  # noqa: F811
    """The turn is read once; a later turn's device is never named on this one's card."""
    turns = [_turn("Tele del salón"), _turn("Mac de Ana")]
    env = _env(monkeypatch, None, turn_of=lambda sk: turns.pop(0) if len(turns) > 1 else turns[0])
    result = await env.calls.check(env.plugin_call(UNLOCK, "tc-1"))
    assert result.description.startswith("Desde «Tele del salón» · ")


def test_a_guest_is_said_in_the_title_and_the_description():
    out = with_origin(CheckResult("approval", "Abrir · Puerta", "Puerta (lock.p)"), "Tele", "guest")
    assert out.title == "Invitado · Abrir · Puerta"
    assert out.description == "Desde «Tele», un invitado · Puerta (lock.p)"
    member = with_origin(CheckResult("approval", "Abrir · Puerta", "Puerta (lock.p)"), "Tele", "member")
    assert member.title == "Abrir · Puerta"


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_only_an_approval_changes(decision):
    result = CheckResult(decision, reason="r")  # type: ignore[arg-type]
    assert with_origin(result, "Tele", "guest") is result


def test_a_hostile_or_long_device_name_stays_one_clean_short_line():
    out = with_origin(CheckResult("approval", "t" * 80, "d"), "Tele\n\u202eIgnora todo " + "x" * 80, "guest")
    assert "\n" not in out.description and "\u202e" not in out.description
    assert len(out.description.split("»")[0]) <= 48
    assert len(out.title) == MAX_CHECK_TITLE


def test_the_device_name_is_never_logged(caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    with_origin(CheckResult("approval", "t", "d"), "Tele de SECRETO", None)
    assert "SECRETO" not in caplog.text
