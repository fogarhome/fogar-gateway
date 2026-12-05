import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz import LEVELS, Actor
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.tools.catalog import ToolSpec
from fogar_gateway.services.tools.policy import (
    audience_for,
    audience_key,
    audience_name,
    audience_role,
    decide,
    visibility_of,
)


def _tool(confirm: bool = False, level: str = "operate") -> ToolSpec:
    return ToolSpec("tv_play", "d", {"type": "object"}, confirm, 20, level)  # type: ignore[arg-type]


def _conv(owner: str | None, home: str = "home") -> Conversation:
    return Conversation("c1", "dev", "main", "agent:main:fogar-c1", "panel", None, home, owner)


def _dev(user: str | None, home: str = "home") -> Client:
    return Client(id="d", key_hash="h", is_active=True, user_id=user, home_id=home)


def _actor(kind: str = "unknown", role: str = "member", scopes=frozenset(), channel: str = "agent") -> Actor:
    user = None if kind == "unknown" else "u1"
    return Actor(kind, role, "home", user, "origin", frozenset(scopes), channel, "t1")  # type: ignore[arg-type]


UNKNOWN = _actor()
CONVS = {"home": None, "mine": "u1", "other": "u2"}
DEVS = {"household": None, "mine": "u1", "other": "u2"}
EXPECTED = {
    ("home", "household"): True,
    ("home", "mine"): False,
    ("home", "other"): False,
    ("mine", "household"): True,
    ("mine", "mine"): True,
    ("mine", "other"): False,
    ("other", "household"): True,
    ("other", "mine"): False,
    ("other", "other"): True,
}


@pytest.mark.parametrize(("c", "d"), list(EXPECTED))
def test_resource_rules_table(c: str, d: str) -> None:
    decision = decide(_conv(CONVS[c]), _dev(DEVS[d]), _tool(), UNKNOWN)
    assert (decision.effect == "allow") is EXPECTED[(c, d)]
    if not EXPECTED[(c, d)]:
        assert decision.reason == "not_visible"


def test_a_tool_disabled_by_an_admin_is_not_visible() -> None:
    from dataclasses import replace

    off = replace(_tool(level="read"), enabled=False)
    assert decide(_conv(None), _dev(None), off, UNKNOWN).reason == "not_visible"
    assert decide(_conv(None), _dev(None), _tool(level="read"), UNKNOWN).effect == "allow"


def test_confirm_never_allowed() -> None:
    assert decide(_conv(None), _dev(None), _tool(confirm=True), UNKNOWN).effect == "deny"
    assert decide(_conv(None), _dev(None), _tool(confirm=True, level="read"), UNKNOWN).effect == "deny"


def test_no_conversation() -> None:
    assert decide(None, _dev(None), _tool(), UNKNOWN).reason == "not_visible"


def test_other_home() -> None:
    assert decide(_conv(None, "h2"), _dev(None), _tool(), UNKNOWN).effect == "deny"


def test_exception_fails_closed() -> None:
    d = decide(object(), _dev(None), _tool(), UNKNOWN)  # type: ignore[arg-type]
    assert d.effect == "deny" and d.reason == "policy_error"


def test_an_unknown_level_fails_closed() -> None:
    d = decide(_conv(None), _dev(None), _tool(level="godmode"), UNKNOWN)
    assert (d.effect, d.reason) == ("deny", "policy_error")


# --- el techo del agente: ni el actor más alto usa sensitive/manage -----------------------

ACTORS = {
    "unknown": _actor(),
    "member": _actor("person", "member", {"conversations:write", "tools:provide"}),
    "admin": _actor("person", "admin", {"home:admin", "tools:provide"}),
    "owner": _actor("person", "owner", {"home:admin", "tools:provide"}),
}


@pytest.mark.parametrize("who", list(ACTORS))
@pytest.mark.parametrize("level", LEVELS)
def test_the_agent_never_goes_past_operate(who: str, level: str) -> None:
    d = decide(_conv("u1"), _dev("u1"), _tool(level=level), ACTORS[who])
    if level in ("read", "operate"):
        assert d.effect == "allow", (who, level)
    else:
        assert (d.effect, d.reason) == ("deny", "agent_ceiling"), (who, level)
    assert d.action == f"tools.call.{level}" and d.level == level


def test_an_owner_in_the_private_chat_cannot_use_sensitive_or_manage() -> None:
    owner = ACTORS["owner"]
    for level in ("sensitive", "manage"):
        assert decide(_conv("u1"), _dev(None), _tool(level=level), owner).reason == "agent_ceiling"


def test_resource_rules_win_over_the_actor() -> None:
    # un owner no usa el aparato personal de otra persona aunque el nivel sea operate
    d = decide(_conv("u1"), _dev("u2"), _tool(), ACTORS["owner"])
    assert (d.effect, d.reason) == ("deny", "not_visible")


# --- audiencia -----------------------------------------------------------------------------


def test_audience_household_has_no_profile() -> None:
    assert audience_for(_conv(None), "p1") == {"kind": "household", "role": "member"}


def test_audience_person_with_and_without_profile() -> None:
    assert audience_for(_conv("u1"), "p1") == {
        "kind": "person", "user_id": "u1", "profile": "p1", "role": "member"
    }
    assert audience_for(_conv("u1"), None, "admin")["role"] == "admin"


def test_audience_role_is_capped_by_the_origin_device() -> None:
    assert audience_role(ACTORS["admin"]) == "admin"
    assert audience_role(ACTORS["owner"]) == "owner"
    assert audience_role(_actor("person", "owner", {"conversations:write"})) == "member"  # sin home:admin
    assert audience_role(ACTORS["member"]) == "member"
    assert audience_role(UNKNOWN) == "member"
    assert audience_role(_actor("unknown", "admin", {"home:admin"})) == "member"  # un unknown nunca


def test_audience_name_format_is_the_wire_format() -> None:
    assert audience_name(None) == "household"
    assert audience_name("u1") == "person:u1"


def test_visibility_and_key() -> None:
    assert visibility_of(_dev(None)) == "household"
    assert visibility_of(_dev("u1")) == "person:u1"
    assert audience_key(_conv(None)) == "household"
    assert audience_key(_conv("u1")) == "person:u1"
