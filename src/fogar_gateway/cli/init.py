"""
init.py
~~~~~~~
`fogar-gw init`: prepara una instalación nueva (decisión 5 de M14c: el gateway no crea nunca
una BD por su cuenta). Crea el directorio base (700), `config.env` (600) con un
`ADMIN_TOKEN` aleatorio y la BD migrada. No toca nada que ya exista.
"""

import os
import secrets

import click

from fogar_gateway import paths
from fogar_gateway.cli import config as cfg
from fogar_gateway.cli.api import ApiError
from fogar_gateway.cli.output import Out

# --json carries the code; people read the Spanish sentence.
CONFIG_TEXT = {"created": "creada, con un ADMIN_TOKEN aleatorio",
               "exists": "ya existía, no se toca"}
DB_TEXT = {"not_sqlite": "DATABASE_URL no es un fichero SQLite: no se crea nada",
           "exists": "ya existía, no se toca (se migra sola al arrancar)",
           "created": "creada y migrada"}


@click.command()
@click.pass_context
def init(ctx: click.Context) -> None:
    """Prepara una instalación nueva; no toca lo que ya exista."""
    try:
        _init(ctx)
    except OSError as e:  # base sin permiso de escritura, disco lleno…: sin traceback
        raise ApiError(f"No se puede preparar {e.filename or paths.home()}: {e.strerror or e}. "
                       "Revisa los permisos de la base (--home o FOGAR_GATEWAY_HOME).") from None


def _init(ctx: click.Context) -> None:
    out = Out(ctx.find_root().obj["json"])
    os.umask(0o077)  # 700 y 600 desde el primer momento
    paths.home().mkdir(parents=True, exist_ok=True)
    config = paths.config_file()
    try:
        with open(config, "x") as f:
            f.write(f"ADMIN_TOKEN={secrets.token_urlsafe(32)}\n")
        config_state = "created"
    except FileExistsError:
        config_state = "exists"

    settings, errors, _ = cfg.load()
    if errors:
        out.error(f"La configuración no es válida: {'; '.join(errors)}. "
                  "Corrígela y vuelve a ejecutar `fogar-gw init`.")
        raise click.exceptions.Exit(1)
    db = paths.sqlite_file(settings.DATABASE_URL)
    if db is None:
        db_state = "not_sqlite"
    elif db.exists():
        db_state = "exists"
    else:
        from fogar_gateway.db import database

        database.CREATE_DB = True
        try:
            database.run_migrations()
        finally:
            database.dispose_engine()
        db_state = "created"

    if out.as_json:
        out.json({"base": str(paths.home()), "config": {"path": str(config), "state": config_state},
                  "db": {"path": str(db) if db else None, "state": db_state}})
        return
    config_text, db_text = CONFIG_TEXT[config_state], DB_TEXT[db_state]
    out.pairs([("base", paths.home()), ("configuración", f"{config}: {config_text}"),
               ("BD", f"{db}: {db_text}" if db else db_text)])
    if ctx.find_root().invoked_subcommand != "onboard":  # el asistente ya es el paso siguiente
        out.message("Siguiente paso: completa config.env (OPENCLAW_TOKEN…) y arranca con `fogar-gw serve`.")
