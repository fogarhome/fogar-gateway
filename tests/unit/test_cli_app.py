"""Raíz de la CLI fogar-gw (M14a, #293)."""

import subprocess
import sys
import tomllib
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

ROOT = Path(__file__).resolve().parents[2]


def test_entry_point_is_declared():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["scripts"]["fogar-gw"] == "fogar_gateway.cli.__main__:main"
    deps = " ".join(project["dependencies"])
    assert "click" in deps and "rich" in deps


def test_no_args_shows_help_and_exits_0():
    from fogar_gateway.cli.app import cli

    r = CliRunner().invoke(cli, [])
    assert r.exit_code == 0
    assert "Usage:" in r.output


def test_python_m_fogar_gateway_cli_help_runs():
    r = subprocess.run(
        [sys.executable, "-m", "fogar_gateway.cli", "--help"], cwd=ROOT, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    assert "fogar-gw" in r.stdout
    for opt in ("--url", "--token", "--json", "--yes"):
        assert opt in r.stdout


def test_lazy_group_lists_commands_without_importing_them(monkeypatch):
    from fogar_gateway.cli import app

    monkeypatch.setitem(app.COMMANDS, "fake", ("fogar_gateway.cli.no_existe:cmd", "Comando de prueba"))
    r = CliRunner().invoke(app.cli, ["--help"])
    assert r.exit_code == 0
    assert "fake" in r.output and "Comando de prueba" in r.output
    assert r.output.index("Otros") < r.output.index("fake")


HEADERS = ["Para empezar", "Día a día", "Entrar", "Servicio", "Avanzado"]


def test_help_groups_commands():
    from fogar_gateway.cli.app import cli

    out = CliRunner().invoke(cli, ["--help"]).output
    positions = [out.index(h) for h in HEADERS]
    assert positions == sorted(positions)
    assert "Por dónde entrar" in out
    assert "Otros" not in out


def test_help_hides_serve():
    from fogar_gateway.cli.app import cli

    out = CliRunner().invoke(cli, ["--help"]).output
    assert not any(line.startswith("  serve") for line in out.splitlines())


_SEEN: list[str] = []


@click.command()
@click.pass_context
def _probe(ctx):
    _SEEN.append(ctx.find_root().obj["url"])


def _url_seen(args, monkeypatch, tmp_path, *, env=None, config=None, gw_url=None):
    """La `url` que reciben los subcomandos con GATEWAY_HOST del entorno o de config.env."""
    from fogar_gateway.cli import app

    monkeypatch.setenv("FOGAR_GATEWAY_HOME", str(tmp_path))
    for name, value in (("GATEWAY_HOST", env), ("FOGAR_GW_URL", gw_url)):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
    if config is not None:
        (tmp_path / "config.env").write_text(config)
    monkeypatch.setitem(app.COMMANDS, "probe", (f"{__name__}:_probe", "x"))
    _SEEN.clear()
    r = CliRunner().invoke(app.cli, [*args, "probe"])
    assert r.exit_code == 0, r.output
    return _SEEN[0]


# 127.0.0.2 solo se puede enlazar en Linux (macOS necesita un alias) y ::1 necesita IPv6.
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="127.0.0.2/::1 enlazables solo en Linux")


# Solo se sigue a una IP literal que esta máquina puede enlazar: la CLI manda X-Admin-Token por HTTP.
@pytest.mark.parametrize("host, expected", [
    pytest.param("127.0.0.2", "http://127.0.0.2:8004", marks=linux_only),  # es de esta máquina
    pytest.param("::1", "http://[::1]:8004", marks=linux_only),
    ("192.0.2.1", "http://127.0.0.1:8004"),  # TEST-NET: no es de esta máquina
    ("198.51.100.7", "http://127.0.0.1:8004"),
    ("fe80::1", "http://127.0.0.1:8004"),  # sin %zona el bind falla
    ("fe80::1%lo", "http://127.0.0.1:8004"),  # con %zona no se usa, aunque la interfaz exista
    ("224.0.0.1", "http://127.0.0.1:8004"),  # multicast y broadcast se enlazan, pero no son el gateway
    ("255.255.255.255", "http://127.0.0.1:8004"),
    ("::ffff:255.255.255.255", "http://127.0.0.1:8004"),
    ("ff02::1", "http://127.0.0.1:8004"),
    ("gw.local", "http://127.0.0.1:8004"),  # un nombre puede resolver a otra máquina
    ("localhost", "http://127.0.0.1:8004"),
    ("0.0.0.0", "http://127.0.0.1:8004"),
    ("::", "http://127.0.0.1:8004"),
    ("", "http://127.0.0.1:8004"),
    ("no es un host", "http://127.0.0.1:8004"),
])
def test_default_url_follows_gateway_host(host, expected, monkeypatch, tmp_path):
    assert _url_seen([], monkeypatch, tmp_path, env=host) == expected


@linux_only
def test_default_url_reads_gateway_host_from_config_env(monkeypatch, tmp_path):
    assert _url_seen([], monkeypatch, tmp_path, config="GATEWAY_HOST=127.0.0.2\n") == "http://127.0.0.2:8004"
    assert _url_seen([], monkeypatch, tmp_path) == "http://127.0.0.2:8004"
    assert _url_seen([], monkeypatch, tmp_path, env="") == "http://127.0.0.1:8004"  # el entorno gana


def test_default_url_without_gateway_host_is_loopback(monkeypatch, tmp_path):
    assert _url_seen([], monkeypatch, tmp_path) == "http://127.0.0.1:8004"


def test_explicit_url_wins_over_gateway_host(monkeypatch, tmp_path):
    explicit = "http://127.0.0.1:8014"
    assert _url_seen(["--url", explicit], monkeypatch, tmp_path, env="127.0.0.2") == explicit
    assert _url_seen([], monkeypatch, tmp_path, env="127.0.0.2", gw_url=explicit) == explicit


def test_token_option_warns_on_stderr_only_when_given_on_the_command_line(monkeypatch, tmp_path):
    from fogar_gateway.cli import app

    monkeypatch.setitem(app.COMMANDS, "probe", (f"{__name__}:_probe", "x"))
    monkeypatch.delenv("FOGAR_GW_TOKEN", raising=False)
    r = CliRunner().invoke(app.cli, ["--token", "secreto-largo", "--json", "probe"])
    assert r.exit_code == 0, r.output
    assert "FOGAR_GW_TOKEN" in r.stderr and "secreto-largo" not in r.stderr
    assert r.stdout == ""  # --json: nada en stdout
    monkeypatch.setenv("FOGAR_GW_TOKEN", "secreto-largo")
    r = CliRunner().invoke(app.cli, ["probe"])
    assert r.exit_code == 0 and r.stderr == ""  # por entorno, sin aviso
    r = CliRunner().invoke(app.cli, ["--token", "x", "probe"], obj={})  # anidada, la del menú
    assert r.exit_code == 0 and r.stderr == ""


def test_serve_still_invocable():
    from fogar_gateway.cli.app import cli

    assert CliRunner().invoke(cli, ["serve", "--help"]).exit_code == 0
