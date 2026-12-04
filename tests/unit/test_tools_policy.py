import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.tools.catalog import ToolSpec
from fogar_gateway.services.tools.policy import (
    audience_for,
    audience_key,
    audience_name,
    may_use,
    visibility_of,
)


def _tool(confirm: bool = False) -> ToolSpec:
    return ToolSpec("tv_play", "d", {"type": "object"}, confirm, 20)


def _conv(owner: str | None, home: str = "home") -> Conversation:
    return Conversation("c1", "dev", "main", "agent:main:fogar-c1", "panel", None, home, owner)


def _dev(user: str | None, home: str = "home") -> Client:
    return Client(id="d", key_hash="h", is_active=True, user_id=user, home_id=home)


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
def test_may_use_table(c: str, d: str) -> None:
    assert may_use(_conv(CONVS[c]), _dev(DEVS[d]), _tool()) is EXPECTED[(c, d)]


def test_confirm_never_allowed() -> None:
    assert may_use(_conv(None), _dev(None), _tool(confirm=True)) is False


def test_no_conversation() -> None:
    assert may_use(None, _dev(None), _tool()) is False


def test_other_home() -> None:
    assert may_use(_conv(None, "h2"), _dev(None), _tool()) is False


def test_exception_fails_closed() -> None:
    assert may_use(object(), _dev(None), _tool()) is False  # type: ignore[arg-type]


def test_audience_household_has_no_profile() -> None:
    assert audience_for(_conv(None), "p1") == {"kind": "household"}


def test_audience_person_with_and_without_profile() -> None:
    assert audience_for(_conv("u1"), "p1") == {"kind": "person", "user_id": "u1", "profile": "p1"}
    assert audience_for(_conv("u1"), None) == {"kind": "person", "user_id": "u1", "profile": None}


def test_audience_name_format_is_the_wire_format() -> None:
    assert audience_name(None) == "household"
    assert audience_name("u1") == "person:u1"


def test_visibility_and_key() -> None:
    assert visibility_of(_dev(None)) == "household"
    assert visibility_of(_dev("u1")) == "person:u1"
    assert audience_key(_conv(None)) == "household"
    assert audience_key(_conv("u1")) == "person:u1"
