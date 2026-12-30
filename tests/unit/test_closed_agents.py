"""Lo único que el gateway puede cambiar en la configuración de OpenClaw."""

import json

import pytest

from fogar_gateway.services.openclaw.client import OpenClawClient
from fogar_gateway.services.openclaw.closed_agents import (
    ALL_GROUPS,
    close_patch,
    create_patch,
    edit_patch,
    is_closed,
    isolation_patch,
    offers_only_allowed,
    remove_patch,
    valid_patch,
)

CREATE = create_patch("joan", "Joan", "/srv/workspace-joan", "m", ALL_GROUPS, "h")
OPEN = {"tools": {"allow": ["exec"], "exec": {"host": "gateway"}, "elevated": {"allowFrom": {}}}}


@pytest.mark.parametrize("params", [
    CREATE, close_patch("joan", OPEN, ALL_GROUPS, "h"), isolation_patch("h"),
    create_patch("joan", "Joan", "/w", "m", ("web", "home"), "h"), close_patch("joan", OPEN, ("tv",), "h"),
    remove_patch("joan", OPEN, "h"), remove_patch("joan", {}, "h"), edit_patch("joan", {"name": "J"}, "h"), edit_patch("joan", {"name": "J", "model": "m"}, "h"),
])
def test_its_changes_pass(params):
    assert valid_patch(params)


def _with(change) -> dict:
    raw = json.loads(CREATE["raw"])
    change(raw)
    return {**CREATE, "raw": json.dumps(raw)}


JOAN = lambda raw: raw["agents"]["entries"]["joan"]  # noqa: E731


@pytest.mark.parametrize("params", [
    {}, {"raw": "{}", "baseHash": "h"}, {"raw": "no", "baseHash": "h"}, {"raw": CREATE["raw"]},
    _with(lambda r: JOAN(r).update(workspace=None)), _with(lambda r: JOAN(r).update(model={"primary": "m"})),
    _with(lambda r: JOAN(r).pop("name")), {**close_patch("joan", OPEN, ALL_GROUPS, "h"), "replacePaths": None},
    {**CREATE, "replacePaths": ["agents.entries"]}, {**CREATE, "force": True},
    _with(lambda r: r.update(gateway={})), _with(lambda r: r["agents"].update(defaults={})),
    _with(lambda r: r["agents"]["entries"].update(otro={})), _with(lambda r: JOAN(r).update(sandbox={})),
    _with(lambda r: JOAN(r)["tools"]["allow"].append("exec")), _with(lambda r: JOAN(r).pop("tools")),
    _with(lambda r: JOAN(r)["tools"].update(exec={"host": "gateway"})),
    # An empty `allow` limits nothing in OpenClaw, and a free list is not one of the closed forms.
    create_patch("joan", "Joan", "/w", "m", (), "h"), close_patch("joan", OPEN, (), "h"),
    _with(lambda r: JOAN(r)["tools"].update(allow=["ha_*", "web_search", "web_fetch"])),
    _with(lambda r: JOAN(r)["tools"].update(allow=["web_search"])),
    edit_patch("joan", {}, "h"), edit_patch("joan", {"model": ""}, "h"), edit_patch("joan", {"workspace": "/"}, "h"),
    edit_patch("joan", {"name": None}, "h"),
    {**remove_patch("joan", OPEN, "h"), "replacePaths": ["agents.entries.main.tools.allow"]},
    {**remove_patch("joan", OPEN, "h"), "replacePaths": "agents.entries.joan."},
    {"raw": '{"tools": {"elevated": {"enabled": true}}}', "baseHash": "h"},
])
async def test_anything_else_never_leaves_the_gateway(params):
    assert not valid_patch(params)
    with pytest.raises(ValueError):
        await OpenClawClient.request(object(), "config.patch", params)  # type: ignore[arg-type]


@pytest.mark.parametrize(("method", "params"), [
    ("sessions.create", {"agentId": "joan", "key": "agent:joan:fogar-1"}),
    ("sessions.create", {"agentId": "joan", "key": "agent:joan:fogar-check", "message": "x"}),
    ("tools.effective", {"sessionKey": "agent:joan:fogar-check"}),
    ("agents.delete", {"agentId": "joan"}), ("agents.delete", {"agentId": "joan", "deleteFiles": False}),
    ("agents.delete", {"agentId": "Jo an", "deleteFiles": True}),
])
async def test_the_check_only_uses_its_own_session_and_an_agent_goes_whole(method, params):
    with pytest.raises(ValueError):
        await OpenClawClient.request(object(), method, params)  # type: ignore[arg-type]


def test_an_answer_it_cannot_read_is_not_closed():
    assert not is_closed({}, ALL_GROUPS) and not is_closed(OPEN, ALL_GROUPS)
    assert offers_only_allowed({"groups": [{"tools": [{"id": "ha_call"}]}]}, ("home",))
    assert not offers_only_allowed({"groups": [{"tools": [{"id": "ha_call"}]}]}, ("web",))
    for payload in ({}, {"groups": None}, {"groups": [{"tools": [{"id": "exec"}]}]}, {"groups": [{"tools": [{}]}]}):
        assert not offers_only_allowed(payload, ALL_GROUPS)


def test_one_that_keeps_the_native_tools_of_another_backend_is_not_closed():
    """Seen live with `clawd` (2026-12-26): without `fs.workspaceOnly` it still had Read, Write and Agent."""
    entry = JOAN(json.loads(CREATE["raw"]))
    assert is_closed(entry, ALL_GROUPS) and not is_closed(entry, ("web",))
    del entry["tools"]["fs"]
    assert not is_closed(entry, ALL_GROUPS)
