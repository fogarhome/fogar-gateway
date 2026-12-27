"""Dónde ejecuta cada agente, a partir de la configuración de OpenClaw."""

import pytest

from fogar_gateway.services.openclaw.execution import execution

BOX = {"mode": "all"}
FULL = {"exec": {"security": "full"}}


def where(agent=None, tools=None, defaults=None):
    config = {"tools": tools or {}, "agents": {"defaults": defaults or {}, "entries": {"a": agent or {}}}}
    [row] = execution(config, ["a"])
    return row["terminal"], row["files"]


@pytest.mark.parametrize(("agent", "tools", "expected"), [
    # Sin caja: en el servidor, también con la lista de green-house.
    ({}, {}, ("server", "server")),
    ({}, {"profile": "full", "deny": ["tts"]}, ("server", "server")),
    ({"tools": {"deny": ["conga__*", "home-assistant__*"]}}, {}, ("server", "server")),
    # Sin terminal: por denegarlo o por una lista que no lo trae.
    ({"tools": {"deny": ["group:runtime", "group:fs"]}}, {}, ("none", "none")),
    ({}, {"deny": ["group:runtime", "group:fs"]}, ("none", "none")),
    ({"tools": {"deny": ["*"]}}, {}, ("none", "none")),
    ({"tools": {"deny": ["Bash"]}}, {}, ("none", "server")),
    ({"tools": {"allow": ["tv_*", "web_fetch"]}}, {}, ("none", "none")),
    ({"tools": {"allow": ["read"]}}, {}, ("none", "server")),
    ({"tools": {"allow": ["*"]}}, {"allow": ["group:runtime"]}, ("server", "none")),
    ({"tools": {"exec": {"security": "deny"}}}, {}, ("none", "server")),
    ({"tools": {"exec": {"mode": "deny"}}}, {}, ("none", "server")),
    # Perfiles.
    ({"tools": {"profile": "messaging"}}, {"profile": "full"}, ("none", "none")),
    ({"tools": {"alsoAllow": ["exec"]}}, {"profile": "minimal"}, ("server", "none")),
    ({"tools": {"profile": "uno-nuevo"}}, {}, ("server", "server")),
    # Con caja: el terminal viene denegado hasta que se permite.
    ({"sandbox": BOX}, {}, ("none", "sandbox")),
    ({"sandbox": BOX, "tools": FULL}, {}, ("sandbox", "sandbox")),
    ({"sandbox": BOX}, {"exec": {"mode": "ask"}}, ("sandbox", "sandbox")),
    # Con caja, pero el terminal puede salir de ella.
    ({"sandbox": BOX, "tools": {"exec": {"host": "gateway"}}}, {}, ("server", "sandbox")),
    ({"sandbox": BOX, "tools": {"exec": {"host": "node"}}}, {}, ("node", "sandbox")),
    ({"sandbox": BOX, "tools": FULL}, {"elevated": {"allowFrom": {"webchat": ["*"]}}}, ("server", "sandbox")),
    ({"sandbox": BOX, "tools": FULL}, {"elevated": {"enabled": False, "allowFrom": {"webchat": ["*"]}}},
     ("sandbox", "sandbox")),
    ({"sandbox": BOX}, {"elevated": {"allowFrom": {"webchat": ["*"]}}}, ("server", "sandbox")),
    # Lo del agente manda sobre lo general, se escriba con `mode` o con `security`.
    ({"tools": FULL}, {"exec": {"mode": "deny"}}, ("server", "server")),
    ({"tools": {"exec": {"security": "deny"}}}, {"exec": {"mode": "full"}}, ("none", "server")),
    ({"sandbox": {"mode": "non-main"}, "tools": FULL}, {}, ("server", "server")),
    ({"sandbox": BOX | {"docker": {"binds": ["/home:/casa"]}}, "tools": FULL}, {}, ("server", "server")),
])
def test_where_an_agent_runs(agent, tools, expected):
    assert where(agent, tools) == expected


def test_the_default_sandbox_applies_unless_the_agent_has_its_own():
    assert where({"tools": FULL}, defaults={"sandbox": BOX}) == ("sandbox", "sandbox")
    assert where({"sandbox": {"mode": "off"}}, defaults={"sandbox": BOX}) == ("server", "server")


def test_an_agent_without_entry_and_the_old_list_shape():
    config = {"agents": {"list": [{"id": "viejo", "tools": {"deny": ["*"]}}]}}
    assert [r["terminal"] for r in execution(config, ["viejo", "main"])] == ["none", "server"]


CLAWD = {"plugins": {"entries": {"multi-clawd": {"config": {"accounts": [{"id": "claw1"}]}}}}}
NO_FILES = {"allow": ["web_fetch"]}


@pytest.mark.parametrize(("agent", "extra", "expected"), [
    ({"model": "clawd/opus"}, {}, "server"),
    ({"model": "claw1/opus"}, {}, "server"),
    ({"model": {"primary": "anthropic/opus", "fallbacks": ["clawd/opus"]}}, {}, "server"),
    ({}, {"defaults": {"model": "clawd/opus"}}, "server"),
    ({"model": {"fallbacks": ["anthropic/opus"]}}, {"defaults": {"model": "clawd/opus"}}, "server"),
    # Lo que se las quita: solo su carpeta, o una caja.
    ({"model": "clawd/opus", "tools": NO_FILES | {"fs": {"workspaceOnly": True}}}, {}, "none"),
    ({"model": "clawd/opus"}, {"tools": {"fs": {"workspaceOnly": True}}}, "none"),
    ({"model": "clawd/opus", "tools": NO_FILES | {"fs": {"workspaceOnly": False}}},
     {"tools": {"fs": {"workspaceOnly": True}}}, "server"),
    ({"model": "clawd/opus", "sandbox": BOX}, {}, "none"),
    # Otros modelos no traen herramientas propias.
    ({"model": "anthropic/opus"}, {"defaults": {"model": "clawd/opus"}}, "none"),
    ({"model": "claude-cli/opus"}, {}, "none"),
])
def test_clawd_keeps_claude_codes_own_file_tools(agent, extra, expected):
    config = CLAWD | {"tools": extra.get("tools", {}), "agents": {
        "defaults": extra.get("defaults", {}), "entries": {"a": {"tools": NO_FILES} | agent}}}
    [row] = execution(config, ["a"])
    assert (row["terminal"], row["files"]) == ("none", expected)


def test_without_the_plugin_there_is_no_clawd():
    assert where({"model": "clawd/opus", "tools": NO_FILES}) == ("none", "none")


def test_odd_shapes_never_hide_a_terminal():
    assert where({"tools": "x", "sandbox": 3}, defaults={"sandbox": []}) == ("server", "server")
    assert where({"tools": {"deny": "exec", "allow": [None]}}) == ("none", "none")
    with pytest.raises(ValueError):
        execution(None, ["a"])
