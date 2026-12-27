"""The only three changes the gateway makes to OpenClaw's configuration: create an agent already closed
(no terminal, no server files, no other conversations), close it again, and the three settings that keep
agents apart. Pure: it builds them, recognises them (`valid_patch`, the guard of `request()`) and reads
the answers. See `docs/openclaw-protocol.md`, "Creating an agent already closed"."""

import json
import posixpath
import re
import secrets
from fnmatch import fnmatchcase
from typing import Any, Final

from fogar_gateway.core.session_key import AGENT_ID_PATTERN

# A closed list: what a new OpenClaw version or plugin brings stays out. `deny` is the second barrier.
ALLOW: Final = ("web_search", "web_fetch", "tv_*", "ha_*", "reminder_*")
_TOOLS: Final[dict[str, Any]] = {
    "allow": list(ALLOW),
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


def _model_id(value: Any) -> str | None:
    value = value.get("primary") if isinstance(value, dict) else value
    return value if isinstance(value, str) and value else None


def default_model(config: Any) -> str | None:
    return _model_id(_dict(_dict(_dict(config).get("agents")).get("defaults")).get("model"))


def models(config: Any) -> list[str]:
    """The models this OpenClaw already uses, the default one first."""
    defaults = _dict(_dict(_dict(config).get("agents")).get("defaults"))
    used = [default_model(config), *_dict(defaults.get("models")),
            *(_model_id(e.get("model")) for e in entries(config).values())]
    return list(dict.fromkeys(m for m in used if isinstance(m, str) and m))


def is_closed(entry: dict) -> bool:
    return entry.get("tools") == _TOOLS and entry.get("subagents") == _SUBAGENTS


def offers_only_allowed(payload: dict) -> bool:
    """`tools.effective`: every tool offered is in the closed list. An unreadable answer is a no."""
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return False
    ids = [_dict(t).get("id") for g in groups for t in (_dict(g).get("tools") or [])]
    return all(isinstance(i, str) and any(fnmatchcase(i.lower(), p) for p in ALLOW) for i in ids)


def isolation(config: Any) -> list[dict[str, Any]]:
    """The three settings of all OpenClaw: what they are now (null = unset) and what they should be."""
    tools = _dict(_dict(config).get("tools"))
    return [
        {"key": f"tools.{block}.{key}", "current": _dict(tools.get(block)).get(key), "proposed": value}
        for block, values in _ISOLATION.items() for key, value in values.items()
    ]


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


def create_patch(agent_id: str, name: str, workspace: str, model: str, base_hash: str) -> dict[str, Any]:
    entry = {"name": name, "workspace": workspace, "model": model, "tools": _TOOLS, "subagents": _SUBAGENTS}
    return _patch({"agents": {"entries": {agent_id: entry}}}, base_hash)


def close_patch(agent_id: str, entry: dict, base_hash: str) -> dict[str, Any]:
    """`config.patch` merges: whatever else someone added under `tools` or `subagents` is removed (null)."""
    now = {"tools": entry.get("tools"), "subagents": entry.get("subagents")}
    closed = _over(now, {"tools": _TOOLS, "subagents": _SUBAGENTS})
    return _patch({"agents": {"entries": {agent_id: closed}}}, base_hash, _lists_of(agent_id))


def isolation_patch(base_hash: str) -> dict[str, Any]:
    return _patch({"tools": _ISOLATION}, base_hash)


def _without_nulls(value: Any) -> Any:
    return {k: _without_nulls(v) for k, v in value.items() if v is not None} if isinstance(value, dict) else value


def valid_patch(params: dict) -> bool:
    """Whether `params` is one of the three changes above, and nothing else."""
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
    if not re.fullmatch(AGENT_ID_PATTERN, agent_id) or not isinstance(entry, dict):
        return False
    if replace is None:  # create it
        return is_closed(entry) and set(entry) == {*_TEXTS, "tools", "subagents"} and all(
            isinstance(entry[k], str) and entry[k] for k in _TEXTS
        )
    return (  # close it again
        replace == _lists_of(agent_id) and set(entry) == {"tools", "subagents"}
        and is_closed(_without_nulls(entry))
    )
