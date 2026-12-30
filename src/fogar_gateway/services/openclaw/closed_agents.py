"""The only five changes the gateway makes to OpenClaw's configuration: create an agent already closed
(no terminal, no server files, no other conversations), close it again (also with other tool groups),
change its name or model, take its entry out (its folder and conversations stay), and the three settings
that keep agents apart. Pure: it builds them, recognises them (`valid_patch`, the guard of `request()`) and reads
the answers. See `docs/openclaw-protocol.md`, "Creating an agent already closed"."""

import json
import posixpath
import re
import secrets
from fnmatch import fnmatchcase
from typing import Any, Final, Literal

from fogar_gateway.core.session_key import AGENT_ID_PATTERN

# A closed list: what a new OpenClaw version or plugin brings stays out. `deny` is the second barrier.
GROUPS: Final[dict[str, tuple[str, ...]]] = {
    "web": ("web_search", "web_fetch"),
    "tv": ("tv_*",),
    "home": ("ha_*",),
    "reminders": ("reminder_*",),
}
ALL_GROUPS: Final = tuple(GROUPS)
Groups = tuple[str, ...]  # in the order of `GROUPS`, never empty: an empty `allow` limits nothing


def _tools(groups: Groups) -> dict[str, Any]:
    return {
        "allow": [tool for g in groups for tool in GROUPS[g]],
        "deny": ["group:runtime", "group:fs", "terminal"],
        "elevated": {"enabled": False},
        # Without it only `claude-cli` takes Claude Code's own tools (Read, Write, Agent…) away: another CLI
        # backend, such as `clawd`, keeps them all whatever `allow` says.
        "fs": {"workspaceOnly": True},
    }


_SUBAGENTS: Final[dict[str, Any]] = {"allowAgents": []}
_ISOLATION: Final[dict[str, Any]] = {
    "sessions": {"visibility": "self"},
    "agentToAgent": {"enabled": False},
    "elevated": {"enabled": False},
}
_TEXTS: Final = ("name", "workspace", "model")
_EDITABLE: Final = frozenset({"name", "model"})


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def entries(config: Any) -> dict[str, dict]:
    """The configured agents by lowercase id. Empty = nothing the gateway may add to (an OpenClaw with
    only its implicit agent, or older than `agents.entries`)."""
    found = _dict(_dict(_dict(config).get("agents")).get("entries"))
    return {str(k).lower(): _dict(v) for k, v in found.items()}


def workspace_for(config_path: Any, agent_id: str) -> str | None:
    """A new one next to OpenClaw's own configuration (by default it would fall inside the default
    agent's folder). Its random suffix is how the gateway tells its agent from one made by hand."""
    if not isinstance(config_path, str) or not posixpath.isabs(config_path):
        return None
    return posixpath.join(posixpath.dirname(config_path), f"workspace-{agent_id}-{secrets.token_hex(4)}")


def model_id(value: Any) -> str | None:
    value = value.get("primary") if isinstance(value, dict) else value
    return value if isinstance(value, str) and value else None


def default_model(config: Any) -> str | None:
    return model_id(_dict(_dict(_dict(config).get("agents")).get("defaults")).get("model"))


def models(config: Any) -> list[str]:
    """The models this OpenClaw already uses, the default one first."""
    defaults = _dict(_dict(_dict(config).get("agents")).get("defaults"))
    used = [default_model(config), *_dict(defaults.get("models")),
            *(model_id(e.get("model")) for e in entries(config).values())]
    return list(dict.fromkeys(m for m in used if isinstance(m, str) and m))


def is_closed(entry: dict, groups: Groups) -> bool:
    """Closed exactly as Fogar would write it with those groups."""
    return bool(groups) and entry.get("tools") == _tools(groups) and entry.get("subagents") == _SUBAGENTS


def offers_only_allowed(payload: dict, groups: Groups) -> bool:
    """`tools.effective`: every tool offered is in its groups. An unreadable answer is a no."""
    allowed = _tools(groups)["allow"]
    offered = payload.get("groups")
    if not isinstance(offered, list):
        return False
    ids = [_dict(t).get("id") for g in offered for t in (_dict(g).get("tools") or [])]
    return all(isinstance(i, str) and any(fnmatchcase(i.lower(), p) for p in allowed) for i in ids)


def isolation(config: Any) -> list[dict[str, Any]]:
    """The three settings of all OpenClaw: what they are now (null = unset) and what they should be."""
    tools = _dict(_dict(config).get("tools"))
    return [
        {"key": f"tools.{block}.{key}", "current": _dict(tools.get(block)).get(key), "proposed": value}
        for block, values in _ISOLATION.items() for key, value in values.items()
    ]


HomeIsolation = Literal["isolated", "not_isolated", "unknown"]
# What `config.get` shows in full only to a client with one of these (`operator.read` alone does not get
# `tools.sessions`): see docs/openclaw-protocol.md, "Creating an agent already closed".
_FULL_VIEW: Final = frozenset({"operator.write", "operator.admin"})


def home_isolation(config: Any, scopes: list[str] | None) -> HomeIsolation:
    """Whether the household conversation may be served: no agent reads or writes another conversation
    (`sessions_*`). `tools.sessions.visibility: "self"` closes that on its own (`agent` already closes
    other agents; `self` also the other people of a shared one), except that with `agentToAgent` on an
    agent's own `tools.agentToAgent.send` list lets it send to other agents' sessions anyway (seen in
    2026.12.5); `agentToAgent` and `elevated` are proposed but do not stop the house otherwise. Unset
    counts as open (OpenClaw's default) only when the gateway would see it; otherwise, or with no
    configuration at all, nobody knows. What is saved: `HomeIsolationGuard` weighs whether it is applied."""
    if not isinstance(config, dict):
        return "unknown"
    tools = _dict(config.get("tools"))
    value = _dict(tools.get("sessions")).get("visibility")
    if value == "self":
        return "not_isolated" if _sends_to_others(config) else "isolated"
    if value is None and not _FULL_VIEW & set(scopes or ()):
        return "unknown"
    return "not_isolated"


def _sends_to_others(config: dict) -> bool:
    """`agentToAgent` not off and some agent (in `agents.entries` or `agents.list`) with a `send` list."""
    if _dict(_dict(config.get("tools")).get("agentToAgent")).get("enabled") is False:
        return False
    agents = _dict(config.get("agents"))
    listed = agents.get("list")
    found = [*_dict(agents.get("entries")).values(), *(listed if isinstance(listed, list) else [])]
    return any(_dict(_dict(_dict(e).get("tools")).get("agentToAgent")).get("send") for e in found)


def _patch(change: dict, base_hash: str, replace: list[str] | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"raw": json.dumps(change), "baseHash": base_hash}
    return params | ({"replacePaths": replace} if replace else {})


def _lists_of(agent_id: str) -> list[str]:
    root = f"agents.entries.{agent_id}"
    return [f"{root}.tools.allow", f"{root}.tools.deny", f"{root}.subagents.allowAgents"]


def _over(now: Any, wanted: Any) -> Any:
    if not isinstance(wanted, dict):
        return wanted
    now = _dict(now)
    return {k: None for k in now if k not in wanted} | {k: _over(now.get(k), v) for k, v in wanted.items()}


def create_patch(
    agent_id: str, name: str, workspace: str, model: str, groups: Groups, base_hash: str
) -> dict[str, Any]:
    entry = {
        "name": name, "workspace": workspace, "model": model, "tools": _tools(groups), "subagents": _SUBAGENTS,
    }
    return _patch({"agents": {"entries": {agent_id: entry}}}, base_hash)


def edit_patch(agent_id: str, change: dict[str, str], base_hash: str) -> dict[str, Any]:
    """Only for an entry just read: on an id OpenClaw does not have, it would create an open one."""
    return _patch({"agents": {"entries": {agent_id: change}}}, base_hash)


def _arrays(value: Any, path: str) -> list[str]:
    """OpenClaw refuses to drop a list that `replacePaths` does not name, also one added by hand."""
    if isinstance(value, list):
        return [path]
    return [p for k, v in _dict(value).items() for p in _arrays(v, f"{path}.{k}")]


def close_patch(agent_id: str, entry: dict, groups: Groups, base_hash: str) -> dict[str, Any]:
    """`config.patch` merges: whatever else someone added under `tools` or `subagents` is removed (null)."""
    now = {"tools": entry.get("tools"), "subagents": entry.get("subagents")}
    closed = _over(now, {"tools": _tools(groups), "subagents": _SUBAGENTS})
    root = f"agents.entries.{agent_id}"
    by_hand = [p for p in _arrays(now, root) if p not in _lists_of(agent_id)]
    return _patch({"agents": {"entries": {agent_id: closed}}}, base_hash, _lists_of(agent_id) + by_hand)


def remove_patch(agent_id: str, entry: dict, base_hash: str) -> dict[str, Any]:
    """Only the entry just read: creating it again with its folder brings everything back."""
    change = {"agents": {"entries": {agent_id: None}}}
    return _patch(change, base_hash, _arrays(entry, f"agents.entries.{agent_id}"))


def isolation_patch(base_hash: str) -> dict[str, Any]:
    return _patch({"tools": _ISOLATION}, base_hash)


def _without_nulls(value: Any) -> Any:
    return {k: _without_nulls(v) for k, v in value.items() if v is not None} if isinstance(value, dict) else value


def _closed_form(entry: dict) -> bool:
    allow = _dict(entry.get("tools")).get("allow")
    allow = allow if isinstance(allow, list) else []
    return is_closed(entry, tuple(g for g, tools in GROUPS.items() if all(t in allow for t in tools)))


def valid_patch(params: dict) -> bool:
    """Whether `params` is one of the five changes above, and nothing else."""
    try:
        change = json.loads(params["raw"])
    except (KeyError, TypeError, ValueError):
        return False
    if not set(params) <= {"raw", "baseHash", "replacePaths"} or not isinstance(params.get("baseHash"), str):
        return False
    replace = params.get("replacePaths")
    if change == {"tools": _ISOLATION}:
        return replace is None
    found = _dict(_dict(_dict(change).get("agents")).get("entries"))
    if len(found) != 1 or change != {"agents": {"entries": found}}:
        return False
    [(agent_id, entry)] = found.items()
    if not re.fullmatch(AGENT_ID_PATTERN, agent_id):
        return False
    if replace is not None and not (isinstance(replace, list) and all(
        isinstance(p, str) and p.startswith(f"agents.entries.{agent_id}.") for p in replace
    )):
        return False
    if entry is None:  # take it out
        return True
    if not isinstance(entry, dict):
        return False
    if replace is None and entry and set(entry) <= _EDITABLE:
        return all(isinstance(v, str) and v for v in entry.values())
    if replace is None:  # create it
        return _closed_form(entry) and set(entry) == {*_TEXTS, "tools", "subagents"} and all(
            isinstance(entry[k], str) and entry[k] for k in _TEXTS
        )
    return (  # close it again
        replace[:3] == _lists_of(agent_id) and set(entry) == {"tools", "subagents"}
        and _closed_form(_without_nulls(entry))
    )
