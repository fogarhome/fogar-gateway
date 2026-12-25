"""`fogar-gw plugin`: el plugin Fogar de OpenClaw, sus versiones y su actualización
(`/system/orchestrator/plugin`). Solo stdlib y la API, como los demás comandos."""

import time
from typing import Any

import click

from fogar_gateway.cli import api
from fogar_gateway.cli.output import Out, confirm
from fogar_gateway.cli.tools import newer

PATH = "/system/orchestrator/plugin"
API_TIMEOUT_S = 15.0  # el gateway puede estar preguntando a GitHub (10 s como mucho)
POLL_S = 1.0
WAIT_S = 10 * 60.0  # el plazo de OpenClaw (5 min) y la comprobación de después (~90 s y cada hello)

CANNOT = {
    "remote_orchestrator": "OpenClaw está en otra máquina: actualízalo allí",
    "openclaw_not_found": "no encuentro el comando de OpenClaw en esta máquina "
                          "(`fogar-gw config set OPENCLAW_BIN /ruta/a/openclaw`)",
}
FAILED = {
    "download_failed": "no se pudo descargar de GitHub",
    "too_large": "el paquete pesa más de lo permitido",
    "checksum_mismatch": "el paquete no coincide con su SHA256SUMS: no se ha instalado nada",
    "consent_required": "trae permisos nuevos y hay que aceptarlos; no se ha instalado nada",
    "install_failed": "OpenClaw no pudo instalarlo (mira `openclaw plugins inspect fogar`)",
    "install_timeout": "OpenClaw tardó más de 5 minutos",
    "not_applied": "OpenClaw lo ha guardado pero sigue con la versión anterior: se aplicará al "
                   "reiniciar OpenClaw (o `openclaw plugins reload fogar` sin turnos en marcha)",
    "internal_error": "error interno del gateway (mira `fogar-gw logs`)",
}


def manual_steps(version: str) -> list[str]:
    """Lo mismo que hace el gateway, a mano en la máquina de OpenClaw."""
    package = f"fogarhome-openclaw-plugin-fogar-{version}.tgz"
    return [
        f"gh release download v{version} -R fogarhome/fogar-openclaw -p {package} -p SHA256SUMS",
        "sha256sum -c --ignore-missing SHA256SUMS",
        f"openclaw plugins install npm-pack:./{package} --force",
    ]


def _client(ctx: click.Context) -> api.Api:
    client = api.from_context(ctx)
    client.timeout = API_TIMEOUT_S
    return client


def _show_manual(out: Out, body: dict[str, Any], version: str | None) -> None:
    reason = body.get("reason")
    out.note(f"Desde aquí no se puede instalar: {CANNOT.get(str(reason), str(reason))}.")
    if version:
        out.note("A mano, en la máquina de OpenClaw:")
        for line in manual_steps(version):
            out.note(f"  {line}")


def _show(out: Out, body: dict[str, Any]) -> None:
    installed, latest = body.get("installed"), body.get("latest")
    available = [v.get("version") for v in body.get("available") or [] if isinstance(v, dict)]
    out.pairs([
        ("instalada", installed or "no se sabe (¿plugin sin instalar u OpenClaw sin conectar?)"),
        ("publicada", latest or "ninguna a la vista"),
        *([("otras", ", ".join(str(v) for v in available[1:]))] if len(available) > 1 else []),
        ("comprobado", body.get("checked_at") or "nunca"),
    ])
    if body.get("warning"):
        out.note("GitHub no ha respondido: es lo último que se sabía.")
    job = body.get("job")
    if isinstance(job, dict):
        out.note(_job_text(job))
    if newer(latest, installed):
        notes = next((v.get("notes") for v in body.get("available") or []
                      if isinstance(v, dict) and v.get("version") == latest), None)
        if notes:
            out.message(f"\nNovedades de {latest}:\n{notes}")
        out.note(f"→ Hay plugin {latest}: fogar-gw plugin update")
        if not body.get("can_install"):
            _show_manual(out, body, str(latest))


def _job_text(job: dict[str, Any]) -> str:
    version, status = job.get("version"), job.get("status")
    if status == "installing":
        return f"Instalando el plugin {version}…"
    if status == "done":
        return f"Plugin {version} instalado."
    return f"La instalación de {version} falló: {FAILED.get(str(job.get('reason')), str(job.get('reason')))}."


def _consent_text(job: dict[str, Any]) -> str:
    consent = job.get("consent")
    consent = consent if isinstance(consent, dict) else {}
    lines = [f"El plugin {job.get('version')} pide permisos nuevos para el agente:"]
    lines += [f"  herramienta {name}" for name in consent.get("tools") or []]
    lines += [f"  otro: {name}" for name in consent.get("other") or []]
    if len(lines) == 1:
        lines.append("  los mismos de antes: OpenClaw pide aceptarlos otra vez")
    return "\n".join(lines)


@click.group()
def plugin() -> None:
    """El plugin Fogar de OpenClaw: versiones y actualización."""


@plugin.command()
@click.pass_context
def check(ctx: click.Context) -> None:
    """Consulta ya las versiones publicadas (como mucho una vez por minuto)."""
    out = Out(ctx.find_root().obj["json"])
    body = _client(ctx).request("POST", f"{PATH}/check")
    if out.as_json:
        out.json(body)
        return
    _show(out, body)


@plugin.command()
@click.argument("version", required=False)
@click.option("--yes", "-y", is_flag=True, help="No preguntar (no acepta permisos nuevos).")
@click.option("--accept-capabilities", is_flag=True,
              help="Aceptar los permisos nuevos que pida el plugin.")
@click.pass_context
def update(ctx: click.Context, version: str | None, yes: bool, accept_capabilities: bool) -> None:
    """Instala VERSION (por defecto, la última publicada) y espera a que OpenClaw la cargue."""
    root = ctx.find_root().obj
    root["yes"] = root["yes"] or yes
    out = Out(root["json"])
    client = _client(ctx)
    body = client.request("GET", PATH)
    installed, latest = body.get("installed"), body.get("latest")
    if version is None and installed and latest and not newer(latest, installed):
        if out.as_json:
            out.json({"installed": installed, "latest": latest, "up_to_date": True})
        else:
            out.ok(f"El plugin {installed} ya está al día.")
        return
    version = version or latest
    if not version:
        raise api.ApiError("No hay versiones publicadas a la vista (¿GitHub no responde?): "
                           "prueba `fogar-gw plugin check`.")
    if not body.get("can_install"):
        if out.as_json:
            out.json({"can_install": False, "reason": body.get("reason"), "version": version,
                      "manual": manual_steps(version)})
        else:
            _show_manual(out, body, version)
        raise click.exceptions.Exit(1)
    confirm(ctx, f"¿Instalar el plugin Fogar {version} (ahora {installed or 'no se sabe'})? "
                 "OpenClaw lo recarga y una herramienta en curso puede fallar una vez.")
    job = _install(client, out, version, {})
    if job.get("reason") == "consent_required":
        if not out.as_json:
            out.message(_consent_text(job))
        if not accept_capabilities:
            if root["yes"] or out.as_json:
                if out.as_json:
                    out.json(job)
                else:
                    out.note("No se ha instalado nada. Si te parece bien: "
                             f"fogar-gw plugin update {version} --accept-capabilities")
                raise click.exceptions.Exit(1)
            confirm(ctx, "¿Aceptar esos permisos e instalarlo?")
        job = _install(client, out, version, {"accept_capabilities": True})
    if out.as_json:
        out.json(job)
    else:
        out.message(_job_text(job))
    if job.get("status") != "done":
        raise click.exceptions.Exit(1)


def _install(client: api.Api, out: Out, version: str, extra: dict[str, Any]) -> dict[str, Any]:
    """Empieza la instalación y espera a que acabe; devuelve el trabajo."""
    client.request("POST", f"{PATH}/install", {"version": version, "confirm": True, **extra})
    if not out.as_json:
        out.note(f"Instalando el plugin {version}…")
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        job = client.request("GET", PATH).get("job")
        if isinstance(job, dict) and job.get("version") == version and job.get("status") != "installing":
            return job
    raise api.ApiError("La instalación sigue en marcha: mira `fogar-gw plugin check` en un rato.")
