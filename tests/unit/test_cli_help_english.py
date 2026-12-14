"""Metavars and placeholders in `--help` are English (command and parameter names always are)."""

import click
import pytest
from click.testing import CliRunner

from fogar_gateway.cli.app import cli

SPANISH_PLACEHOLDERS = ("FICHERO", "CAMPO", "TEXTO", "NOMBRE", "USUARIO", "CARPETA", "<puerto>", "<carpeta>")


def _paths(cmd: click.Command, ctx: click.Context, prefix: tuple[str, ...] = ()):
    yield prefix
    if isinstance(cmd, click.Group):
        for name in cmd.list_commands(ctx):
            sub = cmd.get_command(ctx, name)
            assert sub is not None
            yield from _paths(sub, click.Context(sub, parent=ctx), (*prefix, name))


PATHS = list(_paths(cli, click.Context(cli)))


@pytest.mark.parametrize("path", PATHS, ids=lambda p: " ".join(p) or "fogar-gw")
def test_help_has_no_spanish_placeholders(path):
    r = CliRunner().invoke(cli, [*path, "--help"])
    assert r.exit_code == 0, r.output
    assert not [w for w in SPANISH_PLACEHOLDERS if w in r.output]


@pytest.mark.parametrize("path, metavar", [
    (("onboard",), "--answers FILE"),
    (("clients", "edit"), "FIELD=TEXT|FIELD:=JSON"),
    (("pair",), "FIELD=TEXT|FIELD:=JSON"),
])
def test_help_shows_the_english_metavar(path, metavar):
    assert metavar in CliRunner().invoke(cli, [*path, "--help"]).output.replace("\n", " ")
