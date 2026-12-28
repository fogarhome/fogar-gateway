"""Who speaks on a device (`speaker_role`, docs/client-protocol.md §4): the device says it per message
and the role reaches the actor of every decision of that turn and its audit row, never any text.
"guest" only takes power away, on any device; "member" and "admin" only count on a device with no
person, and a device's "admin" is never more than the home's member role."""

from types import SimpleNamespace

import pytest

from fogar_gateway.services import audit
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.authz.model import speaker_role_of
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.tools import store as tools_store
from fogar_gateway.services.tools.calls import PluginCall, ToolCalls
from fogar_gateway.services.tools.catalog import ToolCatalog

HOUSE = Conversation("hogar", "tele", "main", "agent:main:fogar-hogar", "default", None, "home", None)
MINE = Conversation("mia", "movil", "main", "agent:main:fogar-mia", "default", None, "home", "u-ana")


@pytest.mark.parametrize(
    "value, personal, role",
    [
        (None, False, None), ("member", False, "member"), ("admin", False, "member"),
        ("guest", False, "guest"), ("Guest", False, "guest"), ("", False, "guest"),
        (None, True, None), ("member", True, None), ("admin", True, None),
        ("guest", True, "guest"), ("otro", True, "guest"),
    ],
)
def test_speaker_role_of(value, personal, role):
    assert speaker_role_of(value, personal=personal) == role


@pytest.mark.parametrize("value", [3, True, ["guest"], {"r": 1}])
def test_a_speaker_role_that_is_not_text_is_refused(value):
    with pytest.raises(ValueError):
        speaker_role_of(value, personal=False)


@pytest.mark.parametrize("conversation", [HOUSE, MINE])
@pytest.mark.parametrize("role", [None, "member", "guest"])
async def test_the_turn_speaker_reaches_the_actor_of_its_calls(monkeypatch, conversation, role):
    monkeypatch.setattr(tools_store, "speaker_actions", lambda *a: None)
    monkeypatch.setattr(
        tools_store, "turn_identity", lambda *a: ("admin", frozenset({"home:admin", "home:control"}))
    )
    turn = SimpleNamespace(
        id="turno", ended=False, by_client_id="movil", run_id="run-1", joined=set(), speaker_role=role,
        by_name="Móvil",
    )
    calls = ToolCalls(
        ToolCatalog(), SimpleNamespace(device=lambda cid: None),
        SimpleNamespace(get=lambda sk: conversation), turn_of=lambda sk: turn,
    )
    actor = await calls._actor(
        PluginCall("p", "tv_x", {}, conversation.session_key, "main", "run-1"), conversation
    )
    assert actor.speaker == role
    # Another run than the turn's (a scheduled task) is not that turn: nobody speaks in it.
    other = await calls._actor(
        PluginCall("p", "tv_x", {}, conversation.session_key, "main", "run-2"), conversation
    )
    assert other.speaker is None


def test_the_audit_row_says_who_spoke_with_ids_only():
    actor = Actor("unknown", "member", "home", None, "tele", frozenset(), "agent", "t", speaker="guest")
    row = audit._row(actor, Decision("deny", "insufficient_role", "operate", "tools.call.operate"),
                     now=audit.datetime.now(audit.UTC))
    assert row.detail is not None and '"speaker_role":"guest"' in row.detail
    plain = audit._row(
        Actor("unknown", "member", "home", None, "tele", frozenset(), "agent", "t"),
        Decision("allow", None, "operate", "tools.call.operate"), now=audit.datetime.now(audit.UTC),
    )
    assert plain.detail is None
