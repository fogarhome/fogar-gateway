"""`fogar-gw status` y `fogar-gw version` (M14a, #293)."""

import json
import os
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from fogar_gateway._version import __version__
from fogar_gateway.access import Route
from fogar_gateway.cli import api
from fogar_gateway.cli import status as status_cmd
from fogar_gateway.cli.app import cli
from tests.fakes.cli_api import FakeApi

USERS = [{"username": "sito", "role": "owner", "is_active": True}]
STATE = {
    "gateway": {"started_at": "2026-11-02T10:00:00", "uptime_s": 3725.4, "version": "1.23.0"},
    "services": {
        "orchestrator": {"state": "CONNECTED", "last_error": None},
        "stt": {"provider": "elevenlabs", "state": "CONNECTED", "last_error": None},
        "tts": {"provider": "fogar", "state": "DISCONNECTED", "last_error": "ConnectError"},
    },
    "totals": {"sessions_active": 2, "sessions_opened": 9},
    "sessions": [],
}


DEVICES = [{"id": "a", "is_active": True}, {"id": "b", "is_active": True},
           {"id": "c", "is_active": False}]
HTTPS = [Route("tailscale_https", "https://casa.ts.net/", True, "ok", recommended=True),
         Route("lan", "http://192.168.1.5:8004/", False)]
LAN_ONLY = [Route("lan", "http://192.168.1.5:8004/", False, recommended=True)]


@pytest.fixture(autouse=True)
def _local(monkeypatch):
    """Sin red, sin tailscale ni systemd reales; las vías se cambian con `routes.set`."""
    box = {"routes": HTTPS}
    monkeypatch.setattr(status_cmd, "gateway_instance_id", lambda url: "abc")
    monkeypatch.setattr(status_cmd.acc, "collect", lambda *a, **k: box["routes"])
    monkeypatch.setattr(status_cmd.shutil, "which", lambda name: "/bin/systemctl")
    monkeypatch.setattr("fogar_gateway.cli.service.unit_path", lambda: status_cmd.Path("/nonexistent/unit"))
    return box


def api_ok(state=None, users=None):
    return FakeApi({("GET", "/system/state"): STATE if state is None else state,
                    ("GET", "/home/users"): USERS if users is None else users,
                    ("GET", "/home/devices"): DEVICES})


def run(*args):
    return CliRunner().invoke(cli, list(args))


def test_status_shows_gateway_and_services(use_api):
    use_api(api_ok(STATE, USERS))
    r = run("status")
    assert r.exit_code == 0, r.output
    for text in ("1.23.0", "1 h 2 min", "CONNECTED", "elevenlabs", "DISCONNECTED", "ConnectError",
                 "TTS fogar-speaker · DISCONNECTED"):  # provider fogar shown as its service
        assert text in r.output
    assert "2" in r.output


def test_status_json_is_state_plus_local(use_api):
    use_api(api_ok(STATE, USERS))
    r = run("--json", "status")
    assert r.exit_code == 0
    data = json.loads(r.output)
    assert {k: data[k] for k in STATE} == STATE
    assert "local" in data
    assert data["devices"] == 2


def test_status_unreachable_exits_3(use_api):
    use_api(FakeApi(error=api.ApiError("El gateway no responde en 127.0.0.1:8004.", 3)))
    r = run("status")
    assert r.exit_code == 3
    assert "no responde" in r.output


def test_version_shows_cli_and_gateway(use_api):
    use_api(api_ok(STATE, USERS))
    r = run("version")
    assert r.exit_code == 0
    assert __version__ in r.output and "1.23.0" in r.output


def test_version_without_gateway_still_exits_0(use_api):
    use_api(FakeApi(error=api.ApiError("no responde", 3)))
    r = run("--json", "version")
    assert r.exit_code == 0
    assert json.loads(r.output) == {"cli": __version__, "gateway": None}


def test_version_without_token_still_exits_0(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("FOGAR_GW_TOKEN", raising=False)
    r = run("version")
    assert r.exit_code == 0
    assert __version__ in r.output


# --- robustez (#306) ---


def test_status_tolerates_a_partial_state(use_api):
    use_api(api_ok({"gateway": {}, "services": {"stt": {}}}, []))
    r = run("status")
    assert r.exit_code == 0, r.output
    assert "?" in r.output


def test_version_distinguishes_no_version_from_no_answer(use_api):
    use_api(api_ok({"gateway": {"uptime_s": 1}}, []))
    r = run("version")
    assert r.exit_code == 0
    assert "sin versión" in r.output and "no responde" not in r.output


# --- acceso a OpenClaw (M19) ---


def _with_access(**orch):
    base = {"state": "CONNECTED", "last_error": None, "scopes": None, "admin": False,
            "auth_method": None, "pairing": "unknown", "pairing_request_id": None}
    return {**STATE, "services": {**STATE["services"], "orchestrator": {**base, **orch}}}


def test_status_shows_openclaw_access(use_api):
    state = _with_access(scopes=["operator.read", "operator.write", "operator.admin"], admin=True,
                         auth_method="device_token", pairing="paired")
    use_api(api_ok(state, USERS))
    r = run("status")
    assert r.exit_code == 0, r.output
    assert "admin · token de dispositivo · emparejado" in r.output


def test_status_shows_pending_pairing_with_the_command(use_api):
    state = _with_access(state="RECONNECTING", last_error="orchestrator_pairing_required",
                         pairing="pending", pairing_request_id="req-3")
    use_api(api_ok(state, USERS))
    r = run("status")
    assert "openclaw devices approve req-3" in r.output


def test_status_without_access_fields_has_no_access_line(use_api):
    use_api(api_ok(STATE, USERS))
    row = next(ln for ln in run("status").output.splitlines() if ln.startswith("orquestador"))
    assert "CONNECTED" in row and "admin" not in row and "token" not in row


def test_status_unknown_scopes(use_api):
    state = _with_access(scopes=None, admin=False, auth_method="shared_token", pairing="not_required")
    use_api(api_ok(state, USERS))
    assert "permisos desconocidos · token compartido" in run("status").output


def test_status_disconnected_hides_access(use_api):
    state = _with_access(state="RECONNECTING", pairing="unknown")
    use_api(api_ok(state, USERS))
    row = next(ln for ln in run("status").output.splitlines() if ln.startswith("orquestador"))
    assert "RECONNECTING" in row and "admin" not in row and "token" not in row


# --- cómo entrar, quién y dónde (HTTPS 443/8443) ---


def test_status_shows_routes_people_devices_and_paths(use_api):
    use_api(api_ok())
    r = run("status")
    assert r.exit_code == 0, r.output
    for text in ("https://casa.ts.net/", "http://192.168.1.5:8004/", "sito (dueño)",
                 os.environ["FOGAR_GATEWAY_HOME"], "no instalado"):
        assert text in r.output
    assert any(ln.startswith("dispositivos") and " 2 " in ln for ln in r.output.splitlines())
    assert "fogar-gw access setup" not in r.output


def test_status_warns_about_serve_on_the_gateway_port(use_api, _local):
    # #470: el serve antiguo en el 8004 impide arrancar al gateway tras un reinicio.
    _local["routes"] = [Route("tailscale_https", "https://casa.ts.net/", True, recommended=True),
                        Route("tailscale", "https://casa.ts.net:8004/", True, "conflict",
                              "`tailscale serve` ocupa el 8004 de la tailnet: puede impedir que el gateway arranque")]
    use_api(api_ok())
    r = run("status")
    assert "`tailscale serve` ocupa el 8004" in r.output and "fogar-gw access setup" in r.output


def test_status_hints_a_serve_on_the_gateway_port_that_does_not_answer_https(use_api, _local):
    _local["routes"] = [Route("tailscale_https", "https://casa.ts.net:8004/", True, "unreachable", "tls"),
                        Route("lan", "http://192.168.1.5:8004/", False, recommended=True)]
    use_api(api_ok())
    r = run("status")
    assert "`tailscale serve` del 8004 no responde por HTTPS: `fogar-gw access setup` lo mueve" in r.output


def test_status_no_hint_when_the_serve_on_the_gateway_port_answers(use_api, _local):
    _local["routes"] = [Route("tailscale_https", "https://casa.ts.net:8004/", True, "ok", recommended=True)]
    use_api(api_ok())
    assert "no responde por HTTPS" not in run("status").output


def test_status_hint_when_no_https(use_api, _local):
    _local["routes"] = LAN_ONLY
    use_api(api_ok())
    assert "fogar-gw access setup" in run("status").output


def test_status_hint_skipped_in_docker(use_api, _local, monkeypatch):
    _local["routes"] = LAN_ONLY
    monkeypatch.setattr(status_cmd.acc, "in_docker", lambda: True)
    use_api(api_ok())
    assert "fogar-gw access setup" not in run("status").output


def _own_unit(monkeypatch, tmp_path):
    unit = tmp_path / "u.service"
    unit.write_text(f'Environment=FOGAR_GATEWAY_HOME={os.environ["FOGAR_GATEWAY_HOME"]}\n')
    monkeypatch.setattr("fogar_gateway.cli.service.unit_path", lambda: unit)
    return unit


def test_status_unreadable_unit(use_api, monkeypatch, tmp_path):
    _own_unit(monkeypatch, tmp_path)

    def boom(unit):
        raise PermissionError("no")

    monkeypatch.setattr("fogar_gateway.cli.service._unit_home", boom)
    use_api(api_ok())
    r = run("status")
    assert r.exit_code == 0, r.output
    assert "unidad ilegible" in r.output


def test_status_systemctl_timeout(use_api, monkeypatch, tmp_path):
    _own_unit(monkeypatch, tmp_path)

    def hang(*a, **k):
        raise status_cmd.subprocess.TimeoutExpired("systemctl", 3)

    monkeypatch.setattr(status_cmd.subprocess, "run", hang)
    use_api(api_ok())
    r = run("status")
    assert r.exit_code == 0, r.output
    assert "no se sabe" in r.output


def test_status_without_systemd(use_api, monkeypatch):
    monkeypatch.setattr(status_cmd.shutil, "which", lambda name: None)
    use_api(api_ok())
    r = run("status")
    assert r.exit_code == 0, r.output
    assert "sin servicio (no hay systemd)" in r.output


def _service_json():
    r = run("--json", "status")
    assert r.exit_code == 0, r.output
    return json.loads(r.output)["local"]["service"]


def test_status_json_service_is_an_english_state_code(use_api, monkeypatch, tmp_path):
    use_api(api_ok())
    assert _service_json() == {"state": "not_installed"}
    monkeypatch.setattr(status_cmd.shutil, "which", lambda name: None)
    assert _service_json() == {"state": "no_systemd"}
    monkeypatch.setattr(status_cmd.shutil, "which", lambda name: "/bin/systemctl")
    _own_unit(monkeypatch, tmp_path)
    for rc, state, text in [(0, "active", "activado"), (3, "inactive", "parado")]:
        monkeypatch.setattr(status_cmd.subprocess, "run",
                            lambda *a, rc=rc, **k: SimpleNamespace(returncode=rc))
        assert _service_json() == {"state": state}
        assert text in run("status").output

    def hang(*a, **k):
        raise status_cmd.subprocess.TimeoutExpired("systemctl", 3)

    monkeypatch.setattr(status_cmd.subprocess, "run", hang)
    assert _service_json() == {"state": "unknown"}
    monkeypatch.setattr("fogar_gateway.cli.service._unit_home", lambda unit: tmp_path / "elsewhere")
    assert _service_json() == {"state": "other_base", "home": str(tmp_path / "elsewhere")}
    assert f"instalado para otra base ({tmp_path / 'elsewhere'})" in run("status").output

    def boom(unit):
        raise PermissionError("no")

    monkeypatch.setattr("fogar_gateway.cli.service._unit_home", boom)
    assert _service_json() == {"state": "unreadable"}


def test_status_gateway_down_still_shows_local(use_api):
    use_api(FakeApi(error=api.ApiError("El gateway no responde en 127.0.0.1:8004.", 3)))
    r = run("status")
    assert r.exit_code == 3
    assert os.environ["FOGAR_GATEWAY_HOME"] in r.output
    assert "http://192.168.1.5:8004/" in r.output and "no responde" in r.output


def test_status_json_gateway_down_prints_local(use_api):
    use_api(FakeApi(error=api.ApiError("no responde", 3)))
    r = run("--json", "status")
    assert r.exit_code == 3
    assert "local" in json.loads(r.output[: r.output.rindex("}") + 1])


def _ha(**block):
    return {**STATE, "home_assistant": block}


def test_status_shows_home_assistant_connected(use_api):
    state = _ha(connected=True, device={"id": "d", "name": "HA"}, since="2026-11-30T10:00:00",
                ha_version="2026.11.2", integration_version="0.3.0")
    use_api(api_ok(state, USERS))
    r = run("status")
    assert r.exit_code == 0, r.output
    assert "home assistant" in r.output
    assert "conectado · HA 2026.11.2 · integración 0.3.0" in r.output


def test_status_home_assistant_connected_without_versions(use_api):
    state = _ha(connected=True, device={"id": "d", "name": "HA"}, since="x",
                ha_version=None, integration_version="0.3.0")
    use_api(api_ok(state, USERS))
    out = run("status").output
    assert "conectado · integración 0.3.0" in out
    assert "HA None" not in out
    use_api(api_ok(_ha(connected=True, ha_version=None, integration_version=None), USERS))
    line = next(x for x in run("status").output.splitlines() if "home assistant" in x)
    assert line.rstrip().endswith("conectado")


def test_status_home_assistant_not_connected(use_api):
    use_api(api_ok(_ha(connected=False), USERS))
    assert "sin conectar" in run("status").output


def test_status_old_gateway_without_home_assistant_block(use_api):
    use_api(api_ok(STATE, USERS))
    r = run("status")
    assert "home assistant" in r.output and "sin conectar" in r.output


def test_status_json_carries_home_assistant(use_api):
    use_api(api_ok(_ha(connected=False), USERS))
    data = json.loads(run("--json", "status").output)
    assert data["home_assistant"] == {"connected": False}


def _ha_block(tunnel: dict | None) -> dict:
    block = {"connected": True, "device": {"id": "d", "name": "HA"}, "since": "x",
             "ha_version": "2026.11.2", "integration_version": "0.4.0"}
    if tunnel is not None:
        block["tunnel"] = tunnel
    return block


@pytest.mark.parametrize(
    ("tunnel", "tail"),
    [
        ({"status": "ready", "synced_at": "2026-11-30T10:00:00+00:00", "entities": 412},
         "conectado · HA 2026.11.2 · integración 0.4.0 · 412 entidades"),
        ({"status": "syncing", "synced_at": None, "entities": 0},
         "conectado · HA 2026.11.2 · integración 0.4.0 · sincronizando"),
        ({"status": "disconnected", "synced_at": None, "entities": 0},
         "conectado · HA 2026.11.2 · integración 0.4.0 · sin túnel"),
        ({"status": "unavailable", "synced_at": None, "entities": 0},
         "conectado · HA 2026.11.2 · integración 0.4.0 · HA no responde"),
        ({"status": "auth_invalid", "synced_at": None, "entities": 0},
         "conectado · HA 2026.11.2 · integración 0.4.0 · HA rechazó al usuario Fogar"),
        ({"status": "disabled", "synced_at": None, "entities": 0},
         "conectado · HA 2026.11.2 · integración 0.4.0 · cortado desde HA"),
    ],
)
def test_status_home_assistant_tunnel(use_api, tunnel, tail):
    use_api(api_ok(_ha(**_ha_block(tunnel)), USERS))
    line = next(x for x in run("status").output.splitlines() if "home assistant" in x)
    assert line.rstrip().endswith(tail), line


def test_status_home_assistant_without_tunnel_block(use_api):
    """Un gateway de la I0 no manda `tunnel`: la línea queda como antes."""
    use_api(api_ok(_ha(**_ha_block(None)), USERS))
    line = next(x for x in run("status").output.splitlines() if "home assistant" in x)
    assert line.rstrip().endswith("conectado · HA 2026.11.2 · integración 0.4.0")


# ---------------------------------------------------------------------------
# Anuncio mDNS (#472)
# ---------------------------------------------------------------------------


def _mdns(**block):
    return {**STATE, "mdns": {"service_type": "_fogar-gateway._tcp.local.", "port": 8004,
                              "https": False, "name": None, "addresses": [], "error": None,
                              **block}}


def _mdns_line(out: str) -> str:
    return next(x for x in out.splitlines() if x.lstrip().startswith("mdns"))


@pytest.mark.parametrize(
    ("block", "text"),
    [
        ({"state": "announced", "name": "Fogar Gateway (casa)", "addresses": ["192.168.1.5"]},
         "anunciado como «Fogar Gateway (casa)» · 192.168.1.5:8004"),
        ({"state": "off"}, "apagado (MDNS_ANNOUNCE=off)"),
        ({"state": "docker"}, "sin anuncio en Docker"),
        ({"state": "no_lan"}, "no escucha en una IP de red local"),
        ({"state": "failed", "error": "OSError"}, "falló (OSError)"),
        ({"state": "starting"}, "anunciándose"),
    ],
)
def test_status_shows_mdns(use_api, block, text):
    use_api(api_ok(_mdns(**block), USERS))
    r = run("status")
    assert r.exit_code == 0, r.output
    assert text in _mdns_line(r.output)


def _tools(**block):
    return {**STATE, "tools": {"status": "ok", "version": "0.1.0", "families": {"tv": ["tv_open"]},
                               "unknown_tools": [], "devices": 1, **block}}


def _tools_line(out: str) -> str:
    return next(x for x in out.splitlines() if x.lstrip().startswith("herramientas"))


@pytest.mark.parametrize(
    ("block", "text"),
    [
        ({}, "plugin Fogar v0.1.0 (tv) · 1 aparato"),
        ({"devices": 2}, "plugin Fogar v0.1.0 (tv) · 2 aparatos"),
        ({"devices": 0}, "plugin Fogar v0.1.0 (tv) · 0 aparatos"),
        ({"status": "missing", "version": None, "families": {}}, "plugin no instalado"),
        ({"status": "unknown"}, "sin comprobar"),
        ({"status": "error"}, "el plugin Fogar no responde bien"),
        ({"unknown_tools": ["tv_x"]}, "no conoce (tv_x)"),
    ],
)
def test_status_shows_tools_line(use_api, block, text):
    use_api(api_ok(_tools(**block), USERS))
    r = run("status")
    assert r.exit_code == 0, r.output
    assert text in _tools_line(r.output)


def test_status_old_gateway_without_tools_block_has_no_line(use_api):
    use_api(api_ok(STATE, USERS))
    assert not any(x.lstrip().startswith("herramientas") for x in run("status").output.splitlines())


def test_status_old_gateway_without_mdns_block_has_no_line(use_api):
    use_api(api_ok(STATE, USERS))
    assert not any(x.lstrip().startswith("mdns") for x in run("status").output.splitlines())


@pytest.mark.parametrize("iid,listening", [("abc", True), (None, False)])
def test_status_tells_collect_whether_the_gateway_listens(monkeypatch, iid, listening):
    seen: list[bool] = []
    monkeypatch.setattr(status_cmd.acc, "collect", lambda *a, **k: seen.append(k["listening"]) or [])
    settings = SimpleNamespace(GATEWAY_HOST="0.0.0.0", DATABASE_URL="sqlite:///x.db")
    status_cmd._local(settings, iid)
    assert seen == [listening]

