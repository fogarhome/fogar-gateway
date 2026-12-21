"""`fogar-gw config show | get | validate` (M14b, #294)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from fogar_gateway import paths
from fogar_gateway.cli.app import cli

ROOT = Path(__file__).resolve().parents[2]
SECRET = "s3cr3t-admin-token-0123456789abcdef"


@pytest.fixture()
def home(monkeypatch, tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setenv("FOGAR_GATEWAY_HOME", str(base))
    for name in ("ADMIN_TOKEN", "OPENCLAW_TOKEN", "TTS_WS_URL", "STT_PROVIDER", "LOG_FORMAT"):
        monkeypatch.delenv(name, raising=False)
    (base / "config.env").write_text(
        f"ADMIN_TOKEN={SECRET}\nOPENCLAW_TOKEN=otro-secreto-largo\nLOG_FORMAT=json\n"
    )
    return base


def run(*args, input=None):
    return CliRunner().invoke(cli, list(args), input=input)


def test_show_gives_origin_and_masks_secrets(home, monkeypatch):
    monkeypatch.setenv("TTS_WS_URL", "tts.local:8005")
    r = run("config", "show")
    assert r.exit_code == 0, r.output
    lines = {line.split()[0]: line for line in r.output.splitlines() if line.strip()}
    assert "json" in lines["LOG_FORMAT"] and "config.env" in lines["LOG_FORMAT"]
    assert "tts.local:8005" in lines["TTS_WS_URL"] and "entorno" in lines["TTS_WS_URL"]
    assert "por defecto" in lines["TURN_TIMEOUT_S"]
    assert "definido" in lines["ADMIN_TOKEN"]
    assert "vacío" in lines["TRANSCRIBER_TOKEN"]
    assert SECRET not in r.output and "otro-secreto-largo" not in r.output


def test_show_json_masks_secrets(home):
    r = run("--json", "config", "show")
    data = json.loads(r.output)
    assert data["LOG_FORMAT"] == {"value": "json", "origin": str(home / "config.env")}
    assert data["ADMIN_TOKEN"]["value"] == "<set>"
    assert SECRET not in r.output


def test_json_origins_and_empty_secret_are_english_codes(home, monkeypatch):
    monkeypatch.setenv("TTS_WS_URL", "tts.local:8005")
    data = json.loads(run("--json", "config", "show").output)
    assert data["TTS_WS_URL"]["origin"] == "env"
    assert data["TURN_TIMEOUT_S"]["origin"] == "default"
    assert data["TRANSCRIBER_TOKEN"] == {"value": "<empty>", "origin": "default"}
    assert json.loads(run("--json", "config", "get", "TURN_TIMEOUT_S").output)["origin"] == "default"


def test_set_human_output_masks_the_secret_in_spanish(home):
    r = run("config", "set", "OPENCLAW_TOKEN", "-", input="guardado-abc\n")
    assert "OPENCLAW_TOKEN=•••• (definido)" in r.output and "guardado-abc" not in r.output


def test_get_is_case_insensitive(home):
    r = run("config", "get", "log_format")
    assert r.exit_code == 0
    assert "json" in r.output


def test_get_secret_is_masked(home):
    r = run("--json", "config", "get", "ADMIN_TOKEN")
    assert SECRET not in r.output
    assert json.loads(r.output)["value"] == "<set>"


def test_get_unknown_suggests_and_exits_2(home):
    r = run("config", "get", "ADMIN_TOKN")
    assert r.exit_code == 2
    assert "ADMIN_TOKEN" in r.output


def test_validate_ok(home):
    r = run("config", "validate")
    assert r.exit_code == 0, r.output


def test_validate_invalid_value_names_field_not_value(home):
    (home / "config.env").write_text(f"ADMIN_TOKEN={SECRET}\nSTT_PROVIDER=valor-raro-xyz\n")
    r = run("config", "validate")
    assert r.exit_code == 1
    assert "STT_PROVIDER" in r.output and "valor-raro-xyz" not in r.output


def test_validate_empty_admin_token_fails(home):
    (home / "config.env").write_text("OPENCLAW_TOKEN=otro-secreto-largo\n")
    r = run("config", "validate")
    assert r.exit_code == 1
    assert "ADMIN_TOKEN" in r.output


def test_missing_config_env_still_works_with_defaults(home):
    (home / "config.env").unlink()
    r = run("config", "get", "LOG_FORMAT")
    assert r.exit_code == 0
    assert "por defecto" in r.output


def test_cwd_dotenv_is_never_read_even_if_broken(tmp_path):
    # Settings solo lee <base>/config.env: un .env roto en el directorio actual no cuenta (M14c).
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / ".env").write_text("ADMIN_TOKEN=del-cwd\nSTT_PROVIDER=roto\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FOGAR_GATEWAY_HOME": str(tmp_path / "vacia")}
    env.pop("ADMIN_TOKEN", None)
    env.pop("STT_PROVIDER", None)
    r = subprocess.run(
        [sys.executable, "-m", "fogar_gateway.cli", "--json", "config", "get", "ADMIN_TOKEN"],
        cwd=cwd, env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["value"] == "<empty>"


def test_get_secret_plain_is_masked(home):
    r = run("config", "get", "ADMIN_TOKEN")
    assert r.exit_code == 0
    assert SECRET not in r.output and "definido" in r.output


def test_database_url_password_is_masked(home, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw-secreta-123@db.local/gw")
    for args in (("config", "show"), ("--json", "config", "get", "DATABASE_URL")):
        r = run(*args)
        assert "pw-secreta-123" not in r.output
        assert "user:" in r.output and "db.local" in r.output


# --- config set / unset (M14d, #296) ---------------------------------------------------------

SPECIAL = ["a b", "x#y", '"q"', "k=v", "$HOME", "it's \\ ok", ""]


def _env(home):
    return home / "config.env"


@pytest.mark.parametrize("value", SPECIAL)
def test_set_roundtrips_special_values(home, value):
    from dotenv import dotenv_values

    from fogar_gateway.cli import config as cfg

    r = run("config", "set", "TTS_WS_URL", value)
    assert r.exit_code == 0, r.output
    assert dotenv_values(_env(home))["TTS_WS_URL"] == value
    settings, errors, _ = cfg.load()
    assert errors == [] and value == settings.TTS_WS_URL


def test_set_value_with_interpolation_is_refused(home):
    before = _env(home).read_bytes()
    r = run("config", "set", "TTS_WS_URL", "${HOME}x")
    assert r.exit_code == 1
    assert _env(home).read_bytes() == before


def test_set_invalid_writes_nothing(home):
    before = _env(home).read_bytes()
    r = run("config", "set", "STT_PROVIDER", "nope")
    assert r.exit_code == 1
    assert _env(home).read_bytes() == before
    assert [p.name for p in home.iterdir()] == ["config.env"]


@pytest.mark.parametrize("field", ["TRUSTED_PROXIES"])
@pytest.mark.parametrize(
    "value",
    [
        "127.0.0.1;::1", "localhost", "192.168.1.0/0", "192.168.1.5/24", "::1%eth0", "::/0",
        "0.0.0.0/1", "128.0.0.0/1", "10.0.0.0/7", "::/1", "8000::/1", "::ffff:0:0/96", "::/80",
    ],
)
def test_set_invalid_network_list_writes_nothing(home, field, value):
    # F-r3-1: no son secretos, así que se dice qué entrada falla.
    before = _env(home).read_bytes()
    r = run("config", "set", field, f"127.0.0.1, {value}")
    assert r.exit_code == 1
    assert field in r.output and f"«{value}»" in r.output and "«127.0.0.1»" not in r.output
    assert _env(home).read_bytes() == before


def test_set_valid_network_list(home):
    r = run("config", "set", "TRUSTED_PROXIES", " 192.168.1.0/24 , fd12:3456::/48 ")
    assert r.exit_code == 0, r.output


def test_validate_marks_invalid_network_list(home):
    # Una entrada mala en config.env no rompe la carga: validate (y doctor) la señalan.
    (home / "config.env").write_text(f"ADMIN_TOKEN={SECRET}\nTRUSTED_PROXIES=127.0.0.1;::1\n")
    r = run("config", "validate")
    assert r.exit_code == 1
    assert "TRUSTED_PROXIES" in r.output and "«127.0.0.1;::1»" in r.output
    assert "ningún peer cuenta como proxy" in r.output


def test_validate_fails_on_wide_networks(home):
    (home / "config.env").write_text(f"ADMIN_TOKEN={SECRET}\nTRUSTED_PROXIES=0.0.0.0/1,128.0.0.0/1\n")
    r = run("--json", "config", "validate")
    assert r.exit_code == 1
    checks = [c for c in json.loads(r.output) if c["check"] == "TRUSTED_PROXIES"]
    assert [c["level"] for c in checks] == ["fail"]
    assert "«0.0.0.0/1»" in checks[0]["detail"] and "«128.0.0.0/1»" in checks[0]["detail"]


def test_host_bits_hint_only_for_host_bits(home):
    r = run("config", "set", "TRUSTED_PROXIES", "192.168.1.5/24,localhost")
    assert r.exit_code == 1
    assert "«192.168.1.5/24» (bits de host: 192.168.1.0/24)" in r.output
    assert "«localhost» (no es una IP ni un CIDR)" in r.output


def test_validate_only_warns_on_host_bits(home):
    # El gateway acepta 192.168.1.5/24 (= 192.168.1.0/24): aviso, no fallo; `config set` sí lo rechaza.
    (home / "config.env").write_text(f"ADMIN_TOKEN={SECRET}\nTRUSTED_PROXIES=192.168.1.5/24\n")
    r = run("--json", "config", "validate")
    assert r.exit_code == 0, r.output
    checks = [c for c in json.loads(r.output) if c["check"] == "TRUSTED_PROXIES"]
    assert [c["level"] for c in checks] == ["warn"] and "192.168.1.5/24" in checks[0]["detail"]
    assert "válid" not in checks[0]["detail"]


def test_set_new_failing_check_aborts(home):
    # Vaciar ADMIN_TOKEN crea un check `fail` nuevo (el sin definir no lo era).
    before = _env(home).read_bytes()
    r = run("config", "set", "ADMIN_TOKEN", "-", input="\n")
    assert r.exit_code == 1
    assert _env(home).read_bytes() == before


@pytest.mark.parametrize("current", [SECRET, "corto"])
def test_set_short_admin_token_is_refused(home, current):
    """D-r5-1: < 32 caracteres → exit 1 sin escribir ni mostrar el valor, aunque el actual
    ya sea corto (el filtro de «fallo nuevo» no lo frenaría)."""
    _env(home).write_text(f"ADMIN_TOKEN={current}\n")
    before = _env(home).read_bytes()
    r = run("config", "set", "ADMIN_TOKEN", "-", input="y" * 31 + "\n")
    assert r.exit_code == 1 and "32" in r.output
    assert "y" * 31 not in r.output
    assert _env(home).read_bytes() == before
    r = run("config", "set", "ADMIN_TOKEN", "-", input="z" * 32 + "\n")
    assert r.exit_code == 0, r.output
    assert f"ADMIN_TOKEN={'z' * 32}" in _env(home).read_text()


def test_set_admin_token_with_spaces_or_non_ascii_is_refused(home):
    """D-r6-2: 32 caracteres que no son ASCII imprimible sin espacios no valen."""
    before = _env(home).read_bytes()
    for value in ("abc" + " " * 29, "ñ" * 32):
        r = run("config", "set", "ADMIN_TOKEN", "-", input=value + "\n")
        assert r.exit_code == 1 and "32" in r.output
    assert _env(home).read_bytes() == before


@pytest.mark.parametrize("current", [SECRET, "corto"])
def test_unset_admin_token_is_always_refused(home, current):
    """F-r6-3: aunque el actual ya sea corto (y por tanto no «empeore» ningún check)."""
    _env(home).write_text(f"ADMIN_TOKEN={current}\n")
    before = _env(home).read_bytes()
    r = run("config", "unset", "ADMIN_TOKEN")
    assert r.exit_code == 1
    assert _env(home).read_bytes() == before


@pytest.mark.parametrize(
    "name", ["HANDSHAKE_TIMEOUT_S", "TURN_TIMEOUT_S", "IDLE_TIMEOUT_S", "PUSH_TTS_DRAIN_TIMEOUT_S"]
)
def test_set_zero_timeout_is_refused(home, name):
    """A-r6-1: un 0 deja el gateway inservible; se rechaza al escribir."""
    before = _env(home).read_bytes()
    assert run("config", "set", name, "0").exit_code == 1
    assert _env(home).read_bytes() == before


def test_validate_fails_on_short_admin_token(home):
    _env(home).write_text("ADMIN_TOKEN=corto-pero-no-vacio\n")
    r = run("--json", "config", "validate")
    assert r.exit_code == 1
    [check] = [c for c in json.loads(r.output) if c["check"] == "ADMIN_TOKEN"]
    assert check["level"] == "fail" and "32" in check["detail"]
    assert "corto-pero-no-vacio" not in r.output


def test_set_keeps_comments_and_mode_600(home):
    _env(home).write_text("# hola\nexport LOG_FORMAT=json\n\nADMIN_TOKEN=abc123\n# fin\n")
    _env(home).chmod(0o644)
    r = run("config", "set", "log_format", "text")
    assert r.exit_code == 0, r.output
    assert _env(home).read_text() == "# hola\nLOG_FORMAT=text\n\nADMIN_TOKEN=abc123\n# fin\n"
    assert _env(home).stat().st_mode & 0o777 == 0o600
    run("config", "set", "TURN_TIMEOUT_S", "30")
    assert _env(home).read_text().endswith("# fin\nTURN_TIMEOUT_S=30\n")


def test_set_secret_as_argument_is_usage_error(home):
    before = _env(home).read_bytes()
    r = run("config", "set", "ADMIN_TOKEN", "nuevo-secreto")
    assert r.exit_code == 2
    assert _env(home).read_bytes() == before


def test_set_secret_from_stdin(home):
    r = run("config", "set", "OPENCLAW_TOKEN", "-", input="nuevo-secreto-largo\n")
    assert r.exit_code == 0, r.output
    assert "OPENCLAW_TOKEN=nuevo-secreto-largo" in _env(home).read_text()
    assert "nuevo-secreto-largo" not in r.output


def test_set_secret_without_value_or_tty_is_usage_error(home):
    assert run("config", "set", "OPENCLAW_TOKEN").exit_code == 2


def test_unset_removes_line(home):
    r = run("config", "unset", "log_format")
    assert r.exit_code == 0, r.output
    assert "LOG_FORMAT" not in _env(home).read_text()
    assert run("config", "unset", "LOG_FORMAT").exit_code == 0  # ya no estaba


def test_set_unknown_name_suggests(home):
    r = run("config", "set", "LOG_FORMT", "json")
    assert r.exit_code == 2
    assert "¿Querías decir LOG_FORMAT?" in r.output
    assert run("config", "unset", "LOG_FORMT").exit_code == 2


def test_set_without_config_env_suggests_init(home):
    _env(home).unlink()
    r = run("config", "set", "LOG_FORMAT", "json")
    assert r.exit_code == 1 and "fogar-gw init" in r.output
    assert not _env(home).exists()


def test_set_without_config_env_in_docker_does_not_suggest_init(home, monkeypatch):
    monkeypatch.setattr("fogar_gateway.access.in_docker", lambda *a: True)
    _env(home).unlink()
    r = run("config", "set", "LOG_FORMAT", "json")
    assert r.exit_code == 1 and "fogar-gw init" not in r.output and "docker-compose" in r.output


def test_set_warns_when_environment_wins(home, monkeypatch):
    monkeypatch.setenv("TURN_TIMEOUT_S", "99")
    r = run("config", "set", "TURN_TIMEOUT_S", "30")
    assert r.exit_code == 0 and "entorno" in r.output


@pytest.fixture()
def systemd(monkeypatch, tmp_path, home):
    from types import SimpleNamespace

    from fogar_gateway.cli import output, service

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    unit = service.unit_path()
    unit.parent.mkdir(parents=True)
    unit.write_text(service.render_unit(Path("/opt/fogar-gw"), paths.home()))
    st = SimpleNamespace(calls=[], active=True, tty=False, healthy=True, fail=False,
                         show="ActiveState=active\nSubState=running\nNRestarts=0\n")
    monkeypatch.setattr(service, "require_systemd", lambda: None)
    monkeypatch.setattr(service, "_probe", lambda url: st.healthy)
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    monkeypatch.setattr(service, "HEALTH_TIMEOUT_S", 0.05)
    monkeypatch.setattr(output, "_stdin_isatty", lambda: st.tty)

    def fake(*args, check=True):
        st.calls.append(args)
        rc = 0 if st.active or args[0] != "is-active" else 3
        if st.fail and args[0] == "restart":
            raise subprocess.CalledProcessError(1, args, "", "boom")
        return subprocess.CompletedProcess(args, rc, st.show if args[0] == "show" else "", "")

    monkeypatch.setattr(service, "systemctl", fake)
    return st


def test_set_offers_restart_when_active(home, systemd):
    r = run("config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 0 and "fogar-gw restart" in r.output
    assert ("restart", "fogar-gateway.service") not in systemd.calls
    systemd.calls.clear()
    r = run("--yes", "config", "set", "LOG_FORMAT", "json")
    assert ("restart", "fogar-gateway.service") in systemd.calls
    systemd.calls.clear()
    systemd.tty = True
    r = run("config", "set", "LOG_FORMAT", "text", input="n\n")  # decir que no no aborta
    assert r.exit_code == 0 and ("restart", "fogar-gateway.service") not in systemd.calls
    r = run("config", "set", "LOG_FORMAT", "json", input="y\n")
    assert ("restart", "fogar-gateway.service") in systemd.calls


def test_set_no_restart_when_inactive_or_no_unit(home, systemd):
    systemd.active = False
    run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert ("restart", "fogar-gateway.service") not in systemd.calls


def test_set_never_restarts_the_unit_of_another_base(home, systemd, tmp_path):
    from fogar_gateway.cli import service

    service.unit_path().write_text(service.render_unit(Path("/opt/fogar-gw"), tmp_path / "prod"))
    r = run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 0, r.output
    assert ("restart", "fogar-gateway.service") not in systemd.calls


# --- ronda de arreglo 1 ----------------------------------------------------------------------


def test_set_validates_without_environment_of_name(home, monkeypatch):
    monkeypatch.setenv("STT_PROVIDER", "fogar")
    before = _env(home).read_bytes()
    r = run("config", "set", "STT_PROVIDER", "nope")
    assert r.exit_code == 1
    assert _env(home).read_bytes() == before
    assert os.environ["STT_PROVIDER"] == "fogar"  # restaurada


@pytest.mark.parametrize("value", ["a\nb", "a\rb"])
def test_set_rejects_newlines(home, value):
    before = _env(home).read_bytes()
    assert run("config", "set", "TTS_WS_URL", value).exit_code == 2
    assert _env(home).read_bytes() == before


def test_set_rejects_newlines_from_stdin(home):
    before = _env(home).read_bytes()
    r = run("config", "set", "OPENCLAW_TOKEN", "-", input="uno\ndos\n")
    assert r.exit_code == 2
    assert _env(home).read_bytes() == before


def test_set_json_yes_is_valid_json(home, systemd):
    r = run("--json", "--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output) == {"name": "LOG_FORMAT", "value": "text", "changed": True,
                                    "restarted": True, "problems": []}
    assert ("restart", "fogar-gateway.service") in systemd.calls


def test_set_report_masks_secret_and_ignores_environment(home, monkeypatch):
    monkeypatch.setenv("OPENCLAW_TOKEN", "del-entorno-xyz")
    r = run("--json", "config", "set", "OPENCLAW_TOKEN", "-", input="guardado-abc\n")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["value"] == "<set>"
    assert "guardado-abc" not in r.output and "del-entorno-xyz" not in r.output
    monkeypatch.setenv("TURN_TIMEOUT_S", "99")
    r = run("--json", "config", "set", "TURN_TIMEOUT_S", "30")
    assert json.loads(r.output)["value"] == "30"


# --- tanda final B ----------------------------------------------------------------------------


def test_set_database_url_password_never_shown(home):
    url = "postgresql://u:pw-secreta-123@h/db"
    for args in (("config", "set", "DATABASE_URL", url), ("--json", "config", "set",
                                                           "DATABASE_URL", url + "x")):
        r = run(*args)
        assert r.exit_code == 0, r.output
        assert "pw-secreta-123" not in r.output
        assert "u:••••@h" in r.output


def test_set_restart_failure_exits_1_with_hint(home, systemd):
    systemd.fail = True
    r = run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 1 and not isinstance(r.exception, subprocess.CalledProcessError)
    assert "LOG_FORMAT=text" in _env(home).read_text()  # guardado
    assert "guardado" in r.output and "fogar-gw logs -n 50" in r.output


def test_set_restart_not_healthy_exits_1(home, systemd):
    systemd.healthy = False
    systemd.show = "ActiveState=failed\nSubState=failed\nNRestarts=0\n"
    r = run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 1 and "fogar-gw logs -n 50" in r.output
    assert "guardado" in r.output


def test_set_restart_still_starting_keeps_its_exit_code(home, systemd):
    from fogar_gateway.cli import service

    systemd.healthy = False  # vivo pero sin responder en el plazo
    r = run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == service.STILL_STARTING_EXIT, r.output
    assert "guardado" in r.output and "no ha arrancado" not in r.output


def test_set_restart_failure_json_keeps_stdout_clean(home, systemd):
    systemd.fail = True
    r = CliRunner().invoke(cli, ["--json", "--yes", "config", "set",
                                                 "LOG_FORMAT", "text"])
    assert r.exit_code == 1 and r.stdout == ""
    assert "guardado" in r.stderr


def test_set_restart_waits_for_healthz(home, systemd, monkeypatch):
    answers = iter([False, False, True])
    monkeypatch.setattr(service_mod(), "_probe", lambda url: next(answers))
    r = run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 0, r.output
    assert list(answers) == []


@pytest.mark.skipif(sys.platform != "linux", reason="127.0.0.2 enlazable solo en Linux")
def test_restart_after_gateway_host_change_waits_on_the_new_url(home, systemd, monkeypatch):
    monkeypatch.delenv("GATEWAY_HOST", raising=False)
    seen = []
    monkeypatch.setattr(service_mod(), "_probe", lambda url: seen.append(url) or True)
    r = run("--yes", "config", "set", "GATEWAY_HOST", "127.0.0.2")  # enlazable en Linux
    assert r.exit_code == 0, r.output
    assert seen[-1] == "http://127.0.0.2:8004"
    seen.clear()
    r = run("--yes", "config", "unset", "GATEWAY_HOST")
    assert r.exit_code == 0, r.output
    assert seen[-1] == "http://127.0.0.1:8004"
    seen.clear()
    r = run("--url", "http://127.0.0.1:8014", "--yes", "config", "set", "GATEWAY_HOST", "127.0.0.2")
    assert r.exit_code == 0, r.output
    assert seen[-1] == "http://127.0.0.1:8014"  # la del usuario no se recalcula


def service_mod():
    from fogar_gateway.cli import service

    return service


def test_set_secret_dash_with_tty_prompts_hidden(home, systemd, monkeypatch):
    import click

    seen = {}
    monkeypatch.setattr(click, "prompt", lambda *a, **kw: seen.update(kw) or "tecleado-oculto")
    systemd.tty = True
    systemd.active = False
    r = run("config", "set", "OPENCLAW_TOKEN", "-")
    assert r.exit_code == 0, r.output
    assert seen["hide_input"] is True
    assert "OPENCLAW_TOKEN=tecleado-oculto" in _env(home).read_text()
    assert "tecleado-oculto" not in r.output  # click no hace eco con hide_input


def test_set_fixes_an_invalid_value_already_in_config_env(home):
    """#359: con un valor que ya no valida (aquí un timeout 0) `config set` y `unset` siguen
    funcionando y lo corrigen, sin traceback ni el valor. En un proceso nuevo: en este,
    `fogar_gateway.core.config` ya está importado y el fallo no se vería."""
    _env(home).write_text(f"ADMIN_TOKEN={SECRET}\nTURN_TIMEOUT_S=0\nIDLE_TIMEOUT_S=0\n")

    def cli_run(*args):
        return subprocess.run([sys.executable, "-m", "fogar_gateway.cli", *args], cwd=ROOT,
                              capture_output=True, text=True, env=os.environ)

    r = cli_run("config", "set", "TURN_TIMEOUT_S", "120")
    assert r.returncode == 0, r.stdout + r.stderr
    r = cli_run("config", "set", "HANDSHAKE_TIMEOUT_S", "0")  # un error nuevo no: legible
    assert r.returncode == 1 and "HANDSHAKE_TIMEOUT_S: greater_than" in r.stdout + r.stderr
    r = cli_run("config", "unset", "IDLE_TIMEOUT_S")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Traceback" not in r.stdout + r.stderr
    assert _env(home).read_text() == f"ADMIN_TOKEN={SECRET}\nTURN_TIMEOUT_S=120\n"


def test_set_and_unset_on_an_unreadable_config_env_fail_with_a_message(home):
    """#359: a config.env that is not UTF-8 broke the core.config import and `config set/unset`
    ended in a traceback. In a fresh process, like the test above."""
    _env(home).write_bytes(b"ADMIN_TOKEN=" + SECRET.encode() + b"\nLOG_LEVEL=\xff\xfe\n")  # not UTF-8
    before = _env(home).read_bytes()
    for args in (("set", "TURN_TIMEOUT_S", "120"), ("unset", "TURN_TIMEOUT_S")):
        r = subprocess.run([sys.executable, "-m", "fogar_gateway.cli", "config", *args], cwd=ROOT,
                           capture_output=True, text=True, env=os.environ)
        out = r.stdout + r.stderr
        assert r.returncode == 1 and "No se puede leer" in out and "UnicodeDecodeError" in out, out
        assert "Traceback" not in out
    assert _env(home).read_bytes() == before


def test_set_only_rejects_its_own_field_and_warns_about_the_rest(home, monkeypatch):
    """F-r7-1: `set`/`unset` solo rechazan que el propio ajuste quede inválido; corregir uno
    siempre se puede, y lo que falla en otros ajustes solo se avisa (sin valores)."""
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    good = "a" * 32
    _env(home).write_text("ADMIN_TOKEN=corto\nTURN_TIMEOUT_S=0\n")
    r = run("config", "set", "TURN_TIMEOUT_S", "10")
    assert r.exit_code == 0, r.output
    assert "Aviso" in r.output and "ADMIN_TOKEN" in r.output and "corto" not in r.output

    _env(home).write_text(f"ADMIN_TOKEN={good}\nTURN_TIMEOUT_S=0\n")
    r = run("config", "set", "STT_PROVIDER", "elevenlabs")  # sin clave: otro ajuste, avisa
    assert r.exit_code == 0, r.output
    assert "TURN_TIMEOUT_S: greater_than" in r.output and "config validate" in r.output
    r = run("config", "set", "TURN_TIMEOUT_S", "10")  # como `validate`: ahora sale la voz
    assert r.exit_code == 0, r.output
    assert "ELEVENLABS_API_KEY" in r.output and "TURN_TIMEOUT_S:" not in r.output

    _env(home).write_text(f"ADMIN_TOKEN={good}\nTTS_VOICE_MAP=no-es-json\n")
    before = _env(home).read_bytes()
    r = run("config", "set", "TURN_TIMEOUT_S", "0")  # el propio ajuste queda inválido
    assert r.exit_code == 1 and "TURN_TIMEOUT_S: greater_than" in r.output
    r = run("config", "set", "TTS_VOICE_MAP", "-", input="{malo\n")
    assert r.exit_code == 1 and "TTS_VOICE_MAP" in r.output
    assert _env(home).read_bytes() == before
    r = run("config", "unset", "TTS_VOICE_MAP")
    assert r.exit_code == 0, r.output
    assert "Aviso" not in r.output
    assert _env(home).read_text() == f"ADMIN_TOKEN={good}\n"
    r = run("--json", "config", "set", "TTS_VOICE_MAP", '{"a":"b"}')
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["problems"] == []


def test_set_validates_its_field_ignoring_other_bad_environment(home, monkeypatch):
    """F-r7-1 (revisión): un ajuste malo en el entorno (aquí un JSON que no se lee) no oculta
    que el propio valor es inválido."""
    monkeypatch.setenv("TTS_VOICE_MAP", "bad")
    before = _env(home).read_bytes()
    r = run("config", "set", "IDLE_TIMEOUT_S", "0")
    assert r.exit_code == 1 and "IDLE_TIMEOUT_S: greater_than" in r.output
    assert _env(home).read_bytes() == before
    assert os.environ["TTS_VOICE_MAP"] == "bad"  # el entorno queda como estaba


@pytest.mark.parametrize("line", ["SHUTDOWN_DRAIN_S=10", "ORCHESTRATOR_RECONNECT_MAX_DURATION=60"])
def test_config_validate_warns_about_retired_key(home, line):
    """5.0: un ajuste retirado se ignora; validate avisa (no falla) y dice qué orden lo quita."""
    key = line.split("=")[0]
    _env(home).write_text(f"ADMIN_TOKEN={SECRET}\n{line}\n")
    r = run("config", "validate")
    assert r.exit_code == 0, r.output
    assert f"! {key}:" in r.output and f"fogar-gw config unset {key}" in r.output
    assert "Traceback" not in r.output


def test_config_validate_unknown_key_says_which_command_fixes_it(home):
    _env(home).write_text(f"ADMIN_TOKEN={SECRET}\nNO_EXISTE_XYZ=1\n")
    r = run("config", "validate")
    assert r.exit_code == 1
    assert "NO_EXISTE_XYZ: extra_forbidden" in r.output
    assert "fogar-gw config unset NO_EXISTE_XYZ" in r.output


def test_config_validate_warns_about_stt_audio_gate_auto(home):
    """#422: `STT_AUDIO_GATE=auto` (4.x) ya no tumba nada: se usa energy y validate avisa con la orden."""
    _env(home).write_text(f"ADMIN_TOKEN={SECRET}\nSTT_AUDIO_GATE=auto\n")
    r = run("config", "validate")
    assert r.exit_code == 0, r.output
    assert "! STT_AUDIO_GATE:" in r.output
    assert "fogar-gw config set STT_AUDIO_GATE energy" in r.output


def test_config_validate_says_which_values_a_literal_takes(home):
    """#422: a value outside the Literal names the valid values, not only `literal_error`."""
    _env(home).write_text(f"ADMIN_TOKEN={SECRET}\nSTT_AUDIO_GATE=loud\n")
    r = run("config", "validate")
    assert r.exit_code == 1
    assert ("STT_AUDIO_GATE: literal_error (usa 'off' o 'energy' con `fogar-gw config set "
            "STT_AUDIO_GATE` o quítalo con `fogar-gw config unset STT_AUDIO_GATE`)") in r.output


@pytest.mark.parametrize("value", ["0", "inf", "nan"])
@pytest.mark.parametrize(
    "name",
    ["ORCHESTRATOR_RECONNECT_INITIAL_BACKOFF", "TTS_RECONNECT_MAX_BACKOFF",
     "TRANSCRIBER_RECONNECT_MAX_DURATION", "TTS_AUTH_TIMEOUT_S", "TRANSCRIBER_READY_TIMEOUT_S",
     "HANDSHAKE_TIMEOUT_S"],
)
def test_set_rejects_non_positive_or_infinite_deadlines(home, name, value):
    """D-r7-1: backoffs y plazos > 0 y finitos."""
    before = _env(home).read_bytes()
    assert run("config", "set", name, value).exit_code == 1
    assert _env(home).read_bytes() == before


# --- ronda 8 -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["a\x0cADMIN_TOKEN=x", "a\u2028b=c", "a\x00b"])
def test_set_rejects_other_line_breaks_and_nul(home, value):
    """F-r8-1, F-r8-3: splitlines también corta en \\x0c, \\u2028…; un segundo `set` dejaba una
    línea suelta en config.env. Un NUL daba un traceback."""
    before = _env(home).read_bytes()
    for args, stdin in ((("TTS_WS_URL", value), None), (("OPENCLAW_TOKEN", "-"), value)):
        r = run("config", "set", *args, input=stdin)
        assert r.exit_code == 1 and "No se ha escrito nada" in r.output, r.output
        assert r.exception is None or isinstance(r.exception, SystemExit)
    assert _env(home).read_bytes() == before


def test_onboard_apply_rejects_line_breaks(home):
    from fogar_gateway.cli import api, config
    from fogar_gateway.cli.output import Out

    before = _env(home).read_bytes()
    with pytest.raises(api.ApiError, match="No se ha escrito nada"):
        config._apply(Out(False), "OPENCLAW_HOST", "h\x0bTURN_TIMEOUT_S=0")
    assert _env(home).read_bytes() == before


@pytest.mark.parametrize("shell_key", [False, True])
def test_set_fatal_problem_warns_first_and_never_restarts(home, systemd, monkeypatch,
                                                          shell_key):
    """F-r8-2: STT_PROVIDER=elevenlabs sin clave en config.env no arranca (el servicio no
    hereda la de esta shell): se avisa y no se reinicia, ni con --yes ni con --json."""
    if shell_key:
        monkeypatch.setenv("ELEVENLABS_API_KEY", "de-la-shell")
    else:
        monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    r = run("--yes", "config", "set", "STT_PROVIDER", "elevenlabs")
    assert r.exit_code == 0, r.output
    assert "ELEVENLABS_API_KEY" in r.output and "no arrancaría" in r.output
    assert ("restart", "fogar-gateway.service") not in systemd.calls
    r = run("--json", "--yes", "config", "set", "STT_PROVIDER", "elevenlabs")
    assert json.loads(r.stdout)["restarted"] is False
    assert "ELEVENLABS_API_KEY" in r.stderr
    assert ("restart", "fogar-gateway.service") not in systemd.calls


def test_set_non_fatal_problem_restarts_and_warns_before(home, systemd, monkeypatch):
    """F-r8-2: un ADMIN_TOKEN corto arranca: se reinicia y el aviso sale antes, también si el
    reinicio falla."""
    _env(home).write_text("ADMIN_TOKEN=corto\n")
    r = run("--yes", "config", "set", "LOG_FORMAT", "text")
    assert r.exit_code == 0, r.output
    assert "ADMIN_TOKEN" in r.output and ("restart", "fogar-gateway.service") in systemd.calls
    systemd.fail = True
    r = run("--json", "--yes", "config", "set", "LOG_FORMAT", "json")
    assert r.exit_code == 1 and r.stdout == ""
    assert "ADMIN_TOKEN" in r.stderr and "guardado" in r.stderr


def test_unset_accepts_retired_key(home):
    """`unset` quita un ajuste retirado que sigue en config.env, aunque ya no sea un campo."""
    _env(home).write_text(f"ADMIN_TOKEN={SECRET}\nORCHESTRATOR_RECONNECT_MAX_DURATION=5\n")
    r = run("config", "unset", "orchestrator_reconnect_max_duration")
    assert r.exit_code == 0, r.output
    assert _env(home).read_text() == f"ADMIN_TOKEN={SECRET}\n"
    assert run("config", "set", "ORCHESTRATOR_RECONNECT_MAX_DURATION", "5").exit_code == 2


def test_validate_names_a_retired_trusted_networks_line(home):
    # 5.0 (#413): TRUSTED_NETWORKS y TRUST_LOOPBACK ya no existen; como los demás ajustes
    # retirados, se ignoran, validate los nombra para quitarlos, y `config unset` los quita.
    (home / "config.env").write_text(
        f"ADMIN_TOKEN={SECRET}\nTRUSTED_NETWORKS=192.168.1.0/24\nTRUST_LOOPBACK=true\n"
    )
    r = run("config", "validate")
    assert r.exit_code == 0, r.output
    assert "fogar-gw config unset TRUSTED_NETWORKS" in r.output
    assert "fogar-gw config unset TRUST_LOOPBACK" in r.output
    assert "192.168" not in r.output
    assert run("config", "unset", "TRUSTED_NETWORKS").exit_code == 0
    assert run("config", "unset", "TRUST_LOOPBACK").exit_code == 0
    assert "TRUSTED_NETWORKS" not in _env(home).read_text()
