"""
app.py
~~~~~~
Grupo raíz de `fogar-gw`. Cada subcomando se importa solo al usarlo: `--help` no
carga ni la API ni `rich` (objetivo < 150 ms, #293).
"""

import importlib
import ipaddress
import os
import socket
from pathlib import Path

import click

from fogar_gateway import paths

DEFAULT_URL = "http://127.0.0.1:8004"

# nombre -> ("módulo:atributo", ayuda corta). La ayuda va aquí para no importar el módulo.
COMMANDS: dict[str, tuple[str, str]] = {
    "access": ("fogar_gateway.cli.access:access", "Por dónde entrar: la URL del panel (access setup: activar HTTPS)."),
    "clients": ("fogar_gateway.cli.clients:clients", "Gestiona los clientes."),
    "config": ("fogar_gateway.cli.config:config", "Configuración: ver, validar y cambiar."),
    "configure": ("fogar_gateway.cli.configure:configure", "Cambia una parte (voz, OpenClaw, acceso) desde un menú."),
    "doctor": ("fogar_gateway.cli.doctor:doctor", "Diagnostica la instalación."),
    "init": ("fogar_gateway.cli.init:init", "Prepara una instalación nueva."),
    "install": ("fogar_gateway.cli.service:install", "Instala y arranca el servicio."),
    "logs": ("fogar_gateway.cli.logs:logs", "Registros del servicio."),
    "migrate": ("fogar_gateway.cli.migrate:migrate", "Copia una instalación Docker a la nativa."),
    "onboard": ("fogar_gateway.cli.onboard:onboard", "Asistente: OpenClaw, voz, servicio y dashboard."),
    "pair": ("fogar_gateway.cli.pair:pair", "Empareja un cliente con un código."),
    "plugin": ("fogar_gateway.cli.plugin:plugin", "El plugin Fogar de OpenClaw: check, update."),
    "serve": ("fogar_gateway.cli.serve:serve", "Arranca el gateway."),
    "start": ("fogar_gateway.cli.service:start", "Arranca el servicio."),
    "status": ("fogar_gateway.cli.status:status", "Estado del gateway y sus servicios."),
    "stop": ("fogar_gateway.cli.service:stop", "Para el servicio."),
    "restart": ("fogar_gateway.cli.service:restart", "Reinicia el servicio."),
    "token": ("fogar_gateway.cli.token:token", "El token de administración (CLI y recuperación), solo en una terminal."),
    "users": ("fogar_gateway.cli.users:users", "Gestiona las personas del hogar."),
    "roles": ("fogar_gateway.cli.roles:roles", "Qué puede hacer cada rol; crea los tuyos."),
    "uninstall": ("fogar_gateway.cli.service:uninstall", "Quita el servicio (con --purge, también los datos)."),
    "version": ("fogar_gateway.cli.version:version", "Versión de la CLI y del gateway."),
}


SECTIONS: list[tuple[str, list[str]]] = [
    ("Para empezar", ["onboard", "configure"]),
    ("Día a día", ["status", "pair", "users", "roles", "clients", "logs"]),
    ("Entrar", ["access"]),
    ("Servicio", ["start", "stop", "restart", "install", "uninstall"]),
    ("Avanzado", ["config", "doctor", "plugin", "token", "migrate", "version", "init"]),
]
# Invocables pero fuera de la ayuda: `serve` lo lanza el servicio, no hace falta a mano.
HIDDEN = {"serve"}


class LazyGroup(click.Group):
    def list_commands(self, ctx: click.Context) -> list[str]:
        return sorted(COMMANDS)

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        if cmd_name not in COMMANDS:
            return None
        module, attr = COMMANDS[cmd_name][0].split(":")
        command: click.Command = getattr(importlib.import_module(module), attr)
        return command

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        sections = [(title, [n for n in names if n in COMMANDS]) for title, names in SECTIONS]
        listed = {n for _, names in sections for n in names} | HIDDEN
        sections.append(("Otros", [n for n in self.list_commands(ctx) if n not in listed]))
        for title, names in sections:
            if names:
                with formatter.section(title):
                    formatter.write_dl([(n, COMMANDS[n][1]) for n in names])


def _set_home(ctx: click.Context, param: click.Parameter, value: str | None) -> None:
    # Antes de importar nada que lea la configuración: Settings lee <base>/config.env al importarse.
    if value:
        os.environ["FOGAR_GATEWAY_HOME"] = str(Path(value).expanduser().absolute())


def _local_url() -> str:
    """URL por defecto del gateway local: si GATEWAY_HOST (entorno o config.env, como Settings) es
    una IP literal de esta máquina, uvicorn no escucha en 127.0.0.1 y hay que llamar a esa. Con un
    nombre, una IP ajena, 0.0.0.0, `::`, vacío o ausente, 127.0.0.1: la CLI manda X-Admin-Token por
    HTTP y no debe salir a otra máquina (DNS/mDNS falsificado, IP reasignada). Nunca lanza."""
    from fogar_gateway.cli import api

    host = next((v for k, v in os.environ.items() if k.upper() == "GATEWAY_HOST"), None)
    if host is None:
        try:
            host = api.read_env_file(paths.config_file()).get("GATEWAY_HOST")
        except api.ApiError:
            host = None
    host = (host or "").strip()
    try:
        ip = ipaddress.ip_address(host)  # un nombre no es una IP: ValueError
        v4 = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:a.b.c.d se juzga como a.b.c.d
        # Una IPv6 con %zona no sirve en la URL; multicast y broadcast se pueden enlazar pero no
        # son el gateway.
        if (ip.is_unspecified or ip.is_multicast or v4 == ipaddress.IPv4Address("255.255.255.255")
                or (ip.version == 6 and ip.scope_id)):
            return DEFAULT_URL
        # bind no toca la red; si falla, la IP no es de esta máquina y el gateway tampoco escucha ahí.
        # shortcut: con net.ipv4.ip_nonlocal_bind=1 (keepalived, HAProxy) el bind acepta cualquier IP
        # y esta comprobación no vale; en ese caso, pasa --url.
        sock = socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((str(ip), 0))
        finally:
            sock.close()
    except (ValueError, OSError):
        return DEFAULT_URL
    return DEFAULT_URL.replace("127.0.0.1", f"[{ip}]" if ip.version == 6 else str(ip))


@click.group(cls=LazyGroup, invoke_without_command=True)
@click.option("--home", metavar="DIR", callback=_set_home, is_eager=True, expose_value=False,
              help="Directorio base (por defecto FOGAR_GATEWAY_HOME o ~/.fogar-gateway).")
@click.option("--url", envvar="FOGAR_GW_URL", default=DEFAULT_URL, show_default=True,
              help="Dirección del gateway.")
@click.option("--token", envvar="FOGAR_GW_TOKEN",
              help="Token de administración. Mejor con FOGAR_GW_TOKEN: aquí queda en el historial "
                   "de la shell y en `ps`.")
@click.option("--json", "as_json", is_flag=True, help="Salida JSON, sin estilo.")
@click.option("--yes", "-y", is_flag=True, help="No preguntar en lo destructivo.")
@click.pass_context
def cli(ctx: click.Context, url: str, token: str | None, as_json: bool, yes: bool) -> None:
    """Administra el gateway de Fogar."""
    url_default = ctx.get_parameter_source("url") == click.core.ParameterSource.DEFAULT
    if url_default:
        url = _local_url()  # el único sitio: todos los comandos leen obj["url"]
    if ctx.obj is None and ctx.get_parameter_source("token") == click.core.ParameterSource.COMMANDLINE:
        click.echo("Aviso: --token queda en el historial de la shell y en `ps`; usa la variable "
                   "FOGAR_GW_TOKEN.", err=True)  # stderr: nunca ensucia la salida de --json
    # url_default: la URL es la calculada, no la del usuario (config set GATEWAY_HOST la recalcula).
    ctx.obj = {"url": url, "url_default": url_default, "token": token, "json": as_json, "yes": yes}
    if ctx.invoked_subcommand is None:
        from fogar_gateway.cli import menu

        # Menú solo en una terminal interactiva y sin --json; si no (scripts, tuberías), ayuda.
        if not as_json and menu.interactive():
            menu.run_menu(ctx)
        else:
            click.echo(ctx.get_help())
