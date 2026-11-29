"""Raíz de la CLI fogar-gw (M14a, #293)."""

import subprocess
import sys
import tomllib
from pathlib import Path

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


def test_serve_still_invocable():
    from fogar_gateway.cli.app import cli

    assert CliRunner().invoke(cli, ["serve", "--help"]).exit_code == 0
