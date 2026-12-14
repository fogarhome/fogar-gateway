"""
configure.py
~~~~~~~~~~~~
`fogar-gw configure`: change one part of an installed gateway from a menu (voice, OpenClaw,
access) with the same steps as `fogar-gw onboard`, each verified before it is saved. Several
sections can be done in a row; at the end the service is restarted once, and only if config.env
changed. Needs a terminal: scripts use `fogar-gw config set` or `fogar-gw onboard --answers`.
"""

import logging

import click

from fogar_gateway import paths
from fogar_gateway.cli import api
from fogar_gateway.cli import config as cfg
from fogar_gateway.cli import onboard as ob
from fogar_gateway.cli.output import MUTED, Out

SECTIONS = [
    ("Voz: STT, TTS y reserva a ElevenLabs", "voice"),
    ("OpenClaw", "openclaw"),
    ("Acceso: por dónde entrar al dashboard (HTTPS, dominio)", "access"),
]
DONE = ("Terminar", "done")
SERVICE_HINT = ("Para configurar esta base sin tocar el servicio, "
                "`fogar-gw --url http://127.0.0.1:<puerto> configure --no-service`.")
APPLY_HINT = "Lo ya guardado se aplica con `fogar-gw restart`."


def _section(out: Out, section: str) -> None:
    settings, _ = cfg._load_or_fail(out)  # fresh: an earlier section may have changed it
    if section == "voice":
        ob._voice(out, None)
    elif section == "openclaw":
        out.step("OpenClaw")
        try:
            ob._openclaw(out, None, settings)
        except api.ApiError as e:
            if e.message != ob.NO_OPENCLAW:  # only "gave up" (nothing written) is swallowed
                raise
            out.message("OpenClaw: sin cambios.", MUTED)
    else:
        from fogar_gateway.cli import access as cli_access

        out.step("Acceso")
        cli_access.access_step(out, None, settings)


@click.command()
@click.option("--no-service", is_flag=True, help="No reinicia el servicio al terminar.")
@click.pass_context
def configure(ctx: click.Context, no_service: bool) -> None:
    """Cambia una parte de la configuración (voz, OpenClaw, acceso) desde un menú."""
    from fogar_gateway.cli import output, service

    out = Out(ctx.find_root().obj["json"])
    if not output._stdin_isatty():
        raise api.ApiError("`fogar-gw configure` pregunta y aquí no hay terminal: en un script, "
                           "`fogar-gw config set` o `fogar-gw onboard --answers FICHERO`.", 1)
    if not paths.config_file().is_file():
        raise api.ApiError("Todavía no hay configuración: ejecuta antes `fogar-gw onboard`.", 1)
    if not no_service:  # before asking anything: never restart another base's service
        service.require_systemd()
        service.own_unit_or_fail(SERVICE_HINT)
    cfg._load_or_fail(out)  # field and type, no traceback
    before = paths.config_file().read_bytes()
    quiet = logging.NullHandler()  # as in onboard: no library WARNING between the questions
    logging.getLogger().addHandler(quiet)
    default: str | None = None
    try:
        while True:
            try:
                section = ob._choose("¿Qué quieres configurar?", [*SECTIONS, DONE], default)
            except (click.Abort, KeyboardInterrupt):  # Ctrl+C at the menu: done
                break
            if section == DONE[1]:
                break
            default = DONE[1]
            try:
                _section(out, section)
            # Ctrl+C at a question (Abort) or during a check (KeyboardInterrupt): back to the menu.
            except (click.Abort, KeyboardInterrupt):
                out.message("Cancelado: lo ya verificado queda guardado.", MUTED)
            except api.ApiError as e:  # e.g. config.env rejects a value: say it, back to the menu
                out.error(e.message)
    finally:
        logging.getLogger().removeHandler(quiet)
    changed = paths.config_file().read_bytes() != before
    out.step("Servicio")
    if not changed:
        out.ok("Sin cambios en la configuración: el servicio sigue como estaba.")
    elif not no_service and service.unit_path().exists():
        try:
            ob._restart_if_changed(ctx, out, None, before)
        except click.Abort:  # Ctrl+C at the question; once restarting, it is not caught
            out.message(f"Sin reiniciar. {APPLY_HINT}", MUTED)
    else:
        out.message(APPLY_HINT, MUTED)
