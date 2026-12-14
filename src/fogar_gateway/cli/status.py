"""`fogar-gw status`: estado del gateway y de sus servicios (GET /system/state)."""

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import click

from fogar_gateway import access as acc
from fogar_gateway import paths
from fogar_gateway.cli import api, openclaw_access
from fogar_gateway.cli import tools as tools_text
from fogar_gateway.cli.access import gateway_instance_id
from fogar_gateway.cli.output import Out
from fogar_gateway.services.scopes import OWNER


def _uptime(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86_400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86_400} d {s % 86_400 // 3600} h"


# The service behind provider `fogar`: the gateway only speaks these two protocols.
FOGAR_SERVICES = {"stt": "fogar-transcriber", "tts": "fogar-speaker"}


def _service(svc: dict[str, Any], kind: str | None = None) -> str:
    provider = svc.get("provider")
    if provider == "fogar" and kind in FOGAR_SERVICES:
        provider = FOGAR_SERVICES[kind]
    text = " · ".join(str(v) for v in (provider, svc.get("state", "?")) if v)
    return f"{text} ({svc['last_error']})" if svc.get("last_error") else text


def _home_assistant(block: Any) -> str:
    """El puente de HA; un gateway sin el bloque (o con otra forma) cuenta como sin conectar."""
    if not isinstance(block, dict) or not block.get("connected"):
        return "sin conectar"
    parts = ["conectado"]
    if block.get("ha_version"):
        parts.append(f"HA {block['ha_version']}")
    if block.get("integration_version"):
        parts.append(f"integración {block['integration_version']}")
    tunnel = block.get("tunnel")
    if isinstance(tunnel, dict):  # un gateway sin túnel (I0) no lo manda
        status = tunnel.get("status")
        if status == "ready":
            parts.append(f"{tunnel.get('entities', 0)} entidades")
        elif status == "syncing":
            parts.append("sincronizando")
        elif status == "unavailable":
            parts.append("HA no responde")
        elif status == "disconnected":
            parts.append("sin túnel")
        elif status == "auth_invalid":
            parts.append("HA rechazó al usuario Fogar")
        elif status == "disabled":
            parts.append("cortado desde HA")
    return " · ".join(parts)


def _mdns(block: Any) -> str | None:
    """El anuncio mDNS (#472); None si el gateway no lo manda (anterior a la 5.2)."""
    if not isinstance(block, dict):
        return None
    state = block.get("state")
    if state == "announced":
        where = ", ".join(f"{a}:{block.get('port')}" for a in block.get("addresses") or [])
        return f"anunciado como «{block.get('name')}» · {where}"
    error = block.get("error")
    return {
        "starting": "anunciándose…",
        "off": "apagado (MDNS_ANNOUNCE=off)",
        "docker": "sin anuncio en Docker (MDNS_ANNOUNCE=on con la red del host)",
        "no_lan": "sin anuncio: no escucha en una IP de red local",
        "failed": f"falló ({error})" if error else "falló",
        "stopped": "retirado",
    }.get(str(state), str(state))


# The JSON carries the state code; people read the Spanish line.
SERVICE_TEXT = {
    "no_systemd": "sin servicio (no hay systemd)",
    "not_installed": "no instalado: fogar-gw install",
    "unreadable": "unidad ilegible",
    "active": "systemd de usuario · activado",
    "inactive": "systemd de usuario · parado",
    "unknown": "systemd de usuario · no se sabe",
}


def _service_state() -> dict[str, str]:
    from fogar_gateway.cli import service as svc

    if shutil.which("systemctl") is None:
        return {"state": "no_systemd"}
    unit = svc.unit_path()
    if not unit.exists():
        return {"state": "not_installed"}
    # Sin la variable en la unidad, systemd usa la base por defecto (como own_unit_or_fail).
    try:
        theirs = svc._unit_home(unit) or (Path.home() / ".fogar-gateway").resolve()
    except OSError:
        return {"state": "unreadable"}
    if theirs != paths.home().resolve():
        return {"state": "other_base", "home": str(theirs)}
    return {"state": _active_state(svc.UNIT_NAME)}


def _service_line(service: dict[str, str]) -> str:
    if service["state"] == "other_base":
        return f"instalado para otra base ({service['home']})"
    return SERVICE_TEXT[service["state"]]


def _active_state(unit_name: str) -> str:
    """`systemctl is-active` con plazo: un systemd colgado no cuelga `status`."""
    try:
        rc = subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit_name],
                            capture_output=True, timeout=3, check=False).returncode
    except (subprocess.TimeoutExpired, OSError):
        return "unknown"
    return "active" if rc == 0 else "inactive"


def _local(settings: Any, instance_id: str | None) -> dict[str, Any]:
    """Lo que se sabe sin preguntar al gateway: servicio, vías de entrada y datos."""
    from fogar_gateway.cli import serve

    routes = acc.collect(settings.GATEWAY_HOST, serve.PORT, acc.configured_public_urls(), instance_id,
                         listening=instance_id is not None)  # responde: escucha
    db = paths.sqlite_file(settings.DATABASE_URL)
    return {
        "service": _service_state(),
        "routes": [r.as_dict() for r in routes],
        "paths": {"home": str(paths.home()), "config": str(paths.config_file()),
                  "db": str(db) if db else "-"},
    }


def _route_note(r: dict[str, Any]) -> str:
    from fogar_gateway.cli.access import _status_text

    if r["recommended"]:
        return "recomendada"
    if r["kind"] == "lan" and not r["https"]:
        return "casa: solo texto, sin micrófono"
    return _status_text(SimpleNamespace(**r))


def _local_rows(local: dict[str, Any]) -> list[tuple[str, Any]]:
    routes = [f"{r['url']}   ({_route_note(r)})" for r in local["routes"]]
    p = local["paths"]
    db = p["db"].removeprefix(p["home"] + "/")
    return [
        ("servicio", _service_line(local["service"])),
        ("entrar", routes[0] if routes else "ninguna vía"),
        *[("", line) for line in routes[1:]],
        ("datos", f"{p['home']}  ({Path(p['config']).name} · {db})"),
    ]


def _hint(out: Out, local: dict[str, Any]) -> None:
    rec = next((r for r in local["routes"] if r["recommended"]), None)
    if (rec is None or not rec["https"]) and not acc.in_docker():
        out.note("→ Sin HTTPS: fogar-gw access setup")
    if conflict := next((r for r in local["routes"] if r["status"] == "conflict"), None):
        out.note(f"→ {conflict['detail']}: fogar-gw access setup lo explica y, si es nuestro, lo mueve")
    from fogar_gateway.cli import serve

    # serve propio en el puerto del gateway (5.2.1): bueno solo si su https llega a este gateway
    if any(r["kind"] == "tailscale_https" and r["status"] != "ok" and urlsplit(r["url"]).port == serve.PORT
           for r in local["routes"]):
        out.note(f"→ `tailscale serve` del {serve.PORT} no responde por HTTPS: `fogar-gw access setup` lo mueve")
    if local["service"]["state"] == "not_installed":
        out.note("→ Para que arranque solo: fogar-gw install")


@click.command()
@click.pass_context
def status(ctx: click.Context) -> None:
    """Estado del gateway, cómo entrar, quién tiene acceso y dónde están los datos."""
    from fogar_gateway.cli import config as cfg

    out = Out(ctx.find_root().obj["json"])
    settings, _ = cfg._load_or_fail(out)
    local = _local(settings, gateway_instance_id(ctx.find_root().obj["url"]))
    client = api.from_context(ctx)
    try:
        state = client.request("GET", "/system/state")
        users = client.request("GET", "/home/users")
        devices = client.request("GET", "/home/devices")
    except api.ApiError as e:
        if e.exit_code != 3:
            raise
        # El gateway parado no impide enseñar cómo se entra y dónde están los datos.
        if out.as_json:
            out.json({"local": local})
        else:
            out.pairs([("gateway", "no responde"), *_local_rows(local)])
            _hint(out, local)
        raise
    active_devices = sum(1 for d in devices if d.get("is_active"))
    if out.as_json:
        out.json({**state, "local": local, "devices": active_devices})
        return
    people = [u for u in users if u["is_active"]]
    owners = [u["username"] for u in people if u["role"] == OWNER]
    # .get con valores por defecto: un gateway de otra versión puede traer otra forma.
    gw, services = state.get("gateway", {}), state.get("services", {})
    uptime = gw.get("uptime_s")
    orch = services.get("orchestrator", {})
    access = openclaw_access.short(orch)
    sessions = state.get("totals", {}).get("sessions_active", "?")
    who = f"{len(people)} · {', '.join(f'{n} (dueño)' for n in owners)}" if owners else (
        f"{len(people)} · sin dueño: créalo con `fogar-gw users add USERNAME --role owner`")
    local_rows = _local_rows(local)
    out.pairs(
        [
            ("gateway", f"en marcha · v{gw.get('version', '?')} · "
                        f"{'?' if uptime is None else _uptime(uptime)}"),
            *local_rows[:-1],
            ("orquestador", _service(orch) + (f" · {access}" if access else "")),
            ("voz", f"STT {_service(services.get('stt', {}), 'stt')} · "
                    f"TTS {_service(services.get('tts', {}), 'tts')}"),
            ("home assistant", _home_assistant(state.get("home_assistant"))),
            *([("mdns", m)] if (m := _mdns(state.get("mdns"))) else []),
            *([("herramientas", t[1])] if (t := tools_text.describe(state.get("tools"))) else []),
            ("personas", who),
            ("dispositivos", f"{active_devices} · {sessions} sesiones abiertas"),
            local_rows[-1],
        ]
    )
    _hint(out, local)
