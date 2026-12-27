"""Where each agent's terminal and file tools run, read from OpenClaw's own configuration
(`config.get`). Pure and read-only. It names the most exposed place the configuration allows: when
in doubt, `server`, never `sandbox` or `none`. See `docs/openclaw-protocol.md`, "Where an agent
runs its commands"."""

from collections.abc import Iterable
from fnmatch import fnmatchcase
from typing import Any, Literal, TypedDict

Place = Literal["none", "sandbox", "server", "node"]

_EXEC = ({"exec", "bash"}, "group:runtime")
_FILES = tuple(({tool}, "group:fs") for tool in ("read", "write", "edit", "apply_patch"))
# Profiles without terminal or file tools; any other one is treated as having them.
_BARE_PROFILES = frozenset({"minimal", "messaging"})


class Execution(TypedDict):
    agent: str
    terminal: Place
    files: Place


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _matches(tool: tuple[set[str], str], patterns: Any) -> bool:
    names, group = tool
    return any(
        fnmatchcase(name, p.strip().lower())
        for p in (patterns if isinstance(patterns, list) else []) if isinstance(p, str)
        for name in (*names, group)
    )


def _offered(tool: tuple[set[str], str], levels: list[dict]) -> bool:
    """`levels`: the `tools` block of the gateway and of the agent. Both filter; deny wins."""
    if any(_matches(tool, level.get("deny")) for level in levels):
        return False
    if any(level.get("allow") and not _matches(tool, level["allow"]) for level in levels):
        return False
    profile = next((p for level in reversed(levels) if (p := level.get("profile"))), None)
    return profile not in _BARE_PROFILES or any(
        _matches(tool, level.get(key)) for level in levels for key in ("allow", "alsoAllow")
    )


def _terminal(levels: list[dict], boxed: bool) -> Place:
    if not _offered(_EXEC, levels):
        return "none"
    blocks = [_dict(level.get("exec")) for level in reversed(levels)]  # the agent's first
    host = next((h for block in blocks if (h := block.get("host"))), None)
    elevated = [_dict(level.get("elevated")) for level in levels]
    escapes = all(e.get("enabled") is not False for e in elevated) and any(
        _dict(elevated[0].get("allowFrom")).values()
    )
    in_box = boxed and host not in ("gateway", "node") and not escapes
    # Inside a sandbox OpenClaw denies exec until it is allowed (seen on 2026.12.18).
    security = next(
        (v for block in blocks if (v := block.get("mode") or block.get("security"))),
        "deny" if in_box else "full",
    )
    if security == "deny":
        return "none"
    if host == "node":
        return "node"
    return "sandbox" if in_box else "server"


def _own_tools_backends(config: dict) -> set[str]:
    """Model prefixes whose CLI keeps its own file tools whatever `allow` and `deny` say.
    shortcut: only the `multi-clawd` plugin is known; add another CLI backend here when one is used."""
    plugin = _dict(_dict(_dict(config.get("plugins")).get("entries")).get("multi-clawd"))
    if not plugin:
        return set()
    settings = _dict(plugin.get("config"))
    accounts = settings.get("accounts")
    ids = [_dict(a).get("id") for a in (accounts if isinstance(accounts, list) else [])]
    return {i for i in ("clawd", _dict(settings.get("pool")).get("id"), *ids) if isinstance(i, str)}


def _providers(model: Any, default: Any = None) -> set[str]:
    """The prefixes of a `model` setting, fallbacks included. One with a primary replaces `default` whole."""
    chain = [model]
    if isinstance(model, dict):
        fallbacks = model.get("fallbacks")
        chain = [model.get("primary"), *(fallbacks if isinstance(fallbacks, list) else [])]
    found = {m.split("/", 1)[0] for m in chain if isinstance(m, str)}
    return found if chain[0] else found | (_providers(default) if default else set())


def execution(config: Any, agents: Iterable[str]) -> list[Execution]:
    """One row per agent, in the order given.

    Raises:
        ValueError: `config` does not look like an OpenClaw configuration.
    """
    if not isinstance(config, dict):
        raise ValueError("config")
    section = _dict(config.get("agents"))
    entries = _dict(section.get("entries"))
    legacy = section.get("list")  # before `agents.entries`
    if isinstance(legacy, list):
        entries = {a["id"]: a for a in legacy if isinstance(a, dict) and "id" in a} | entries
    defaults = _dict(section.get("defaults"))
    default_box = _dict(defaults.get("sandbox"))
    own_tools = _own_tools_backends(config)
    rows: list[Execution] = []
    for agent in agents:
        entry = _dict(entries.get(agent))
        box = _dict(entry.get("sandbox"))
        # `non-main` leaves the agent's main session (other channels, cron) outside the box, and
        # `binds` puts folders of the server inside it.
        boxed = (box.get("mode") or default_box.get("mode")) == "all" and not any(
            _dict(b.get("docker")).get("binds") for b in (box, default_box)
        )
        levels = [_dict(config.get("tools")), _dict(entry.get("tools"))]
        only_folder = next(
            (v for lv in reversed(levels) if (v := _dict(lv.get("fs")).get("workspaceOnly")) is not None), False
        )
        # A sandbox or `workspaceOnly` makes OpenClaw take them away.
        keeps_own = not boxed and only_folder is not True and bool(
            own_tools & _providers(entry.get("model"), defaults.get("model"))
        )
        files = keeps_own or any(_offered(tool, levels) for tool in _FILES)
        rows.append({
            "agent": agent,
            "terminal": _terminal(levels, boxed),
            "files": "none" if not files else "sandbox" if boxed else "server",
        })
    return rows
