"""`fogar-gw plugin check|update` y el aviso de versión nueva en `status`/`doctor`."""

import pytest
from click.testing import CliRunner

from fogar_gateway.cli import api, output
from fogar_gateway.cli import plugin as plugin_cli
from fogar_gateway.cli import tools as tools_text
from fogar_gateway.cli.app import cli
from tests.fakes.cli_api import FakeApi

PATH = "/system/orchestrator/plugin"
OVERVIEW = {
    "installed": "0.2.1",
    "latest": "0.3.0",
    "available": [
        {"version": "0.3.0", "published_at": "2026-12-06T10:00:00Z", "notes": "* recarga segura"},
        {"version": "0.2.1", "published_at": "2026-12-05T10:00:00Z", "notes": ""},
    ],
    "can_install": True,
    "job": None,
    "checked_at": "2026-12-06T12:00:00+00:00",
}


class SequenceApi(FakeApi):
    """Cada GET de la ruta del plugin devuelve el siguiente de `gets` (el último se repite)."""

    def __init__(self, gets, install=None):
        super().__init__({("POST", f"{PATH}/install"): install or {"job": {"status": "installing"}}})
        self.gets = list(gets)

    def request(self, method, path, body=None):
        if (method, path) == ("GET", PATH):
            self.calls.append((method, path, body))
            return self.gets.pop(0) if len(self.gets) > 1 else self.gets[0]
        return super().request(method, path, body)


def run(*args, input=None):
    return CliRunner().invoke(cli, list(args), input=input)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(plugin_cli, "POLL_S", 0)


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(output, "_stdin_isatty", lambda: True)


def _job(status, reason=None, version="0.3.0"):
    return {**OVERVIEW, "job": {"version": version, "status": status,
                                **({"reason": reason} if reason else {})}}


def test_check_shows_installed_latest_and_the_hint(use_api):
    fake = use_api(FakeApi({("POST", f"{PATH}/check"): OVERVIEW}))
    r = run("plugin", "check")
    assert r.exit_code == 0, r.output
    assert "0.2.1" in r.output and "0.3.0" in r.output
    assert "recarga segura" in r.output
    assert "fogar-gw plugin update" in r.output
    assert fake.calls == [("POST", f"{PATH}/check", None)]
    assert fake.timeout == plugin_cli.API_TIMEOUT_S  # el gateway puede estar en GitHub


def test_check_without_install_shows_the_manual_commands(use_api):
    use_api(FakeApi({("POST", f"{PATH}/check"): {
        **OVERVIEW, "can_install": False, "reason": "remote_orchestrator"}}))
    r = run("plugin", "check")
    assert r.exit_code == 0, r.output
    assert "otra máquina" in r.output
    assert "gh release download v0.3.0 -R fogarhome/fogar-openclaw" in r.output
    assert "sha256sum -c" in r.output
    assert "openclaw plugins install npm-pack:./fogarhome-openclaw-plugin-fogar-0.3.0.tgz --force" in r.output


def test_check_says_github_did_not_answer(use_api):
    use_api(FakeApi({("POST", f"{PATH}/check"): {**OVERVIEW, "warning": "github_unavailable"}}))
    assert "GitHub no ha respondido" in run("plugin", "check").output


def test_update_installs_latest_with_yes_and_waits(use_api):
    fake = use_api(SequenceApi([OVERVIEW, _job("installing"), _job("done")]))
    r = run("plugin", "update", "--yes")
    assert r.exit_code == 0, r.output
    assert ("POST", f"{PATH}/install", {"version": "0.3.0", "confirm": True}) in fake.calls
    assert "Plugin 0.3.0 instalado" in r.output


def test_update_a_given_version(use_api):
    fake = use_api(SequenceApi([OVERVIEW, _job("done", version="0.2.1")]))
    r = run("plugin", "update", "0.2.1", "-y")
    assert r.exit_code == 0, r.output
    assert ("POST", f"{PATH}/install", {"version": "0.2.1", "confirm": True}) in fake.calls


def test_update_asks_first(use_api, tty):
    fake = use_api(SequenceApi([OVERVIEW]))
    r = run("plugin", "update", input="n\n")
    assert r.exit_code != 0
    assert "¿Instalar el plugin Fogar 0.3.0" in r.output
    assert not any(m == "POST" for m, _, _ in fake.calls)


def test_update_without_a_terminal_needs_yes(use_api, monkeypatch):
    monkeypatch.setattr(output, "_stdin_isatty", lambda: False)
    fake = use_api(SequenceApi([OVERVIEW]))
    r = run("plugin", "update")
    assert r.exit_code == 2 and "--yes" in r.output
    assert not any(m == "POST" for m, _, _ in fake.calls)


def test_update_failure_exits_1_with_the_reason(use_api):
    use_api(SequenceApi([OVERVIEW, _job("failed", "checksum_mismatch")]))
    r = run("plugin", "update", "--yes")
    assert r.exit_code == 1
    assert "SHA256SUMS" in r.output


CONSENT = {**OVERVIEW, "job": {"version": "0.3.0", "status": "failed", "reason": "consent_required",
                               "consent": {"tools": ["ha_act"], "other": ["hooks"]}}}
ACCEPT = ("POST", f"{PATH}/install", {"version": "0.3.0", "confirm": True, "accept_capabilities": True})


def test_update_shows_the_new_capabilities_and_asks(use_api, tty):
    fake = use_api(SequenceApi([OVERVIEW, CONSENT, _job("done")]))
    r = run("plugin", "update", input="y\ny\n")
    assert r.exit_code == 0, r.output
    assert "ha_act" in r.output and "hooks" in r.output
    assert ACCEPT in fake.calls and "Plugin 0.3.0 instalado" in r.output


def test_update_declining_the_capabilities_installs_nothing(use_api, tty):
    fake = use_api(SequenceApi([OVERVIEW, CONSENT]))
    r = run("plugin", "update", input="y\nn\n")
    assert r.exit_code != 0 and ACCEPT not in fake.calls
    assert "ha_act" in r.output  # llegó a la segunda pregunta


@pytest.mark.parametrize("as_json", [False, True])
def test_yes_does_not_accept_capabilities(use_api, as_json):
    """`--yes` confirma la instalación, no unos permisos que nadie ha visto."""
    fake = use_api(SequenceApi([OVERVIEW, CONSENT]))
    r = run(*(["--json"] if as_json else []), "plugin", "update", "--yes")
    assert r.exit_code == 1 and ACCEPT not in fake.calls
    assert "ha_act" in r.output and (as_json or "--accept-capabilities" in r.output)


def test_accept_capabilities_without_asking(use_api):
    fake = use_api(SequenceApi([OVERVIEW, CONSENT, _job("done")]))
    r = run("plugin", "update", "--yes", "--accept-capabilities")
    assert r.exit_code == 0, r.output
    assert "ha_act" in r.output and ACCEPT in fake.calls


def test_update_when_it_cannot_install_shows_the_manual_way(use_api):
    fake = use_api(SequenceApi([{**OVERVIEW, "can_install": False, "reason": "openclaw_not_found"}]))
    r = run("plugin", "update", "--yes")
    assert r.exit_code == 1
    assert "OPENCLAW_BIN" in r.output and "npm-pack:" in r.output
    assert not any(m == "POST" for m, _, _ in fake.calls)


@pytest.mark.parametrize("installed", ["0.3.0", "0.4.0"])
def test_update_without_version_when_up_to_date_installs_nothing(use_api, monkeypatch, installed):
    monkeypatch.setattr(plugin_cli, "WAIT_S", 0)  # si instalara, que no se quede esperando
    fake = use_api(SequenceApi([{**OVERVIEW, "installed": installed}]))
    r = run("plugin", "update", "--yes")
    assert r.exit_code == 0, r.output
    assert "ya está al día" in r.output
    assert not any(m == "POST" for m, _, _ in fake.calls)


def test_update_an_explicit_version_reinstalls_even_if_up_to_date(use_api):
    fake = use_api(SequenceApi([{**OVERVIEW, "installed": "0.3.0"}, _job("done")]))
    r = run("plugin", "update", "0.3.0", "--yes")
    assert r.exit_code == 0, r.output
    assert ("POST", f"{PATH}/install", {"version": "0.3.0", "confirm": True}) in fake.calls


def test_update_when_it_cannot_install_with_json_is_json(use_api):
    import json

    use_api(SequenceApi([{**OVERVIEW, "can_install": False, "reason": "remote_orchestrator"}]))
    r = run("--json", "plugin", "update", "--yes")
    assert r.exit_code == 1
    body = json.loads(r.output)
    assert body["can_install"] is False and body["reason"] == "remote_orchestrator"
    assert body["manual"] == plugin_cli.manual_steps("0.3.0")


def test_update_without_versions(use_api):
    use_api(SequenceApi([{**OVERVIEW, "latest": None, "available": []}]))
    r = run("plugin", "update", "--yes")
    assert r.exit_code == 1 and "plugin check" in r.output


def test_stable_codes_are_worded():
    """`{"detail": {"code": …}}` sale en castellano (antes salía el dict tal cual)."""
    import io
    import json
    import urllib.error

    def err(status, detail):
        return urllib.error.HTTPError("u", status, "x", {}, io.BytesIO(json.dumps({"detail": detail}).encode()))

    e = api.Api._http_error(err(422, {"code": "unknown_version"}))
    assert "no está entre las publicadas" in e.message and e.exit_code == 2
    assert "en curso" in api.Api._http_error(err(409, {"code": "install_in_progress"})).message
    assert "auditoría" in api.Api._http_error(err(503, {"code": "audit_unavailable"})).message
    assert api.Api._http_error(err(503, None)).message == "Error del gateway (503)."
    assert api.Api._http_error(err(400, "owner_only")).message == api.CODES["owner_only"]


# --- el aviso en status/doctor ---------------------------------------------------------


BLOCK = {"status": "ok", "version": "0.2.1", "families": {"tv": []}, "devices": 1,
         "unknown_tools": []}


def test_describe_says_there_is_a_new_plugin():
    level, text = tools_text.describe({**BLOCK, "latest": "0.3.0", "job": None})
    assert level == "info"
    assert text.endswith("hay plugin 0.3.0 · fogar-gw plugin update")


def test_describe_quiet_when_up_to_date_or_unknown():
    assert tools_text.describe({**BLOCK, "latest": "0.2.1"})[0] == "ok"
    assert tools_text.describe({**BLOCK, "latest": "0.2.0"})[0] == "ok"
    assert tools_text.describe({**BLOCK, "latest": None})[0] == "ok"
    assert tools_text.describe(BLOCK)[0] == "ok"  # un gateway sin el bloque nuevo


def test_describe_shows_an_install_in_progress():
    _, text = tools_text.describe({**BLOCK, "latest": "0.3.0",
                                   "job": {"version": "0.3.0", "status": "installing"}})
    assert "instalando el plugin 0.3.0" in text


def test_newer():
    assert tools_text.newer("0.10.0", "0.9.9")
    assert not tools_text.newer("0.3.0", "0.3.0")
    assert not tools_text.newer("0.3.0", None)
    assert not tools_text.newer(None, "0.3.0")
    assert not tools_text.newer("x.y.z", "0.1.0")
