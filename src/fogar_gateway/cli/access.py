"""`fogar-gw access`: desde dónde se llega al gateway, verificado y con una vía recomendada."""

import json
import re
import shutil
import subprocess
import urllib.request
from typing import Any

import click

from fogar_gateway.cli.output import ACCENT, MUTED, Out

ACCESS_OPTIONS = [
    ("Desde casa (red local)", "lan"),
    ("Casa y Tailscale (desde fuera, sin abrir puertos)", "tailscale"),
    ("Casa y mi dominio (HTTPS con tu proxy)", "domain"),
    ("Casa, Tailscale y mi dominio", "tailscale+domain"),
]
# Puertos HTTPS de la tailnet para un `tailscale serve` nuevo, el primero libre. Nunca el 443 (OpenClaw)
# ni el 8443 (el mando de la TV), ni el del gateway (#470).
SERVE_PORTS = (8444, 8445, 9443, 10443, 18443)
HTTPS_HINT = ("Para hablar con Fogar desde el navegador hace falta HTTPS: activa Tailscale o tu "
              "dominio con `fogar-gw access setup`")


def gateway_instance_id(url: str) -> str | None:
    """El instance_id del gateway en marcha, o None si no responde."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # nunca por un proxy
        with opener.open(f"{url.rstrip('/')}/.well-known/fogar-gateway", timeout=2) as r:
            data = json.load(r)
        iid = data.get("instance_id") if isinstance(data, dict) else None
        return iid if isinstance(iid, str) else None
    except (OSError, ValueError):  # URLError, timeout y JSON ilegible: para la CLI, «no responde»
        return None


def _run_tailscale(args: list[str], exe: str, timeout: float) -> subprocess.CompletedProcess[str]:
    """`tailscale <args>` sin shell ni stdin. Lanza FileNotFoundError si no está, y las de subprocess."""
    path = shutil.which(exe)
    if path is None:
        raise FileNotFoundError(exe)
    return subprocess.run([path, *args], timeout=timeout, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, check=False)


def _first_line(out: str) -> str:
    return next((ln.strip() for ln in out.splitlines() if ln.strip()), "")[:160]


def enable_serve(port: int, gw_port: int, exe: str = "tailscale",
                 timeout: float = 15) -> tuple[str, str]:
    """`tailscale serve --bg` hacia el gateway: ("ok"|"permission"|"https_off"|"error", detail). No lanza."""
    try:
        r = _run_tailscale(["serve", "--bg", f"--https={port}", f"http://127.0.0.1:{gw_port}"], exe, timeout)
    except subprocess.TimeoutExpired as e:  # sin HTTPS en la tailnet imprime el enlace y espera
        out = "\n".join(s.decode(errors="replace") if isinstance(s, bytes) else s or ""
                         for s in (e.stdout, e.stderr))
        m = re.search(r"https://login\.tailscale\.com/\S+", out)
        return ("https_off", m.group(0)) if m else ("error", "TimeoutExpired")
    except (OSError, subprocess.SubprocessError) as e:  # nunca cuelga ni lanza
        return "error", type(e).__name__
    if r.returncode == 0:
        return "ok", ""
    out = f"{r.stdout}\n{r.stderr}"
    if "Access denied" in out or "--operator" in out:
        return "permission", ""
    if m := re.search(r"https://login\.tailscale\.com/\S+", out):
        return "https_off", m.group(0)
    return "error", _first_line(out) or f"exit {r.returncode}"


def disable_serve(port: int, exe: str = "tailscale", timeout: float = 15) -> tuple[str, str]:
    """`tailscale serve --https=<port> off`: ("ok"|"error", detalle). No lanza."""
    try:
        r = _run_tailscale(["serve", f"--https={port}", "off"], exe, timeout)
    except (OSError, subprocess.SubprocessError) as e:  # nunca cuelga ni lanza
        return "error", type(e).__name__
    if r.returncode == 0:
        return "ok", ""
    return "error", _first_line(f"{r.stdout}\n{r.stderr}") or f"exit {r.returncode}"


# Route `detail` codes of `access.verify` that read better in Spanish; the others (tls, dns, ...) are shown as is.
DETAIL_ES = {"network": "red", "not_fogar": "no es Fogar"}


def _status_text(r: Any) -> str:
    return {
        "ok": "verificada",
        "protected": "protegida con Cloudflare Access: no la he podido comprobar",
        "unreachable": f"no responde ({DETAIL_ES.get(r.detail, r.detail)})",
        "other_gateway": "llega a otro gateway",
        "conflict": r.detail,
    }.get(r.status, "sin comprobar")


def show_routes(out: Out, routes: list[Any], label: str = "Recomendada") -> None:
    rec = next((r for r in routes if r.recommended), None)
    if rec:
        out.message(f"{label}: {rec.url}  ({_status_text(rec)})", ACCENT)
    for r in routes:
        if r is not rec:
            out.message(f"{r.url}  ({_status_text(r)})", MUTED)
    if rec and not rec.https:
        out.message(HTTPS_HINT, MUTED)


def _tailscale_url(status: dict[str, Any], port: int) -> str:
    me = status.get("Self")
    dns = str(me.get("DNSName", "")).rstrip(".") if isinstance(me, dict) else ""
    return f"https://{dns or '<tu equipo en la tailnet>'}{'' if port == 443 else f':{port}'}/"


def _disable_old(out: Out, gw_port: int) -> None:
    off, why = disable_serve(gw_port)
    if off == "ok":
        out.message(f"Apagado el `tailscale serve` del {gw_port}.")
    else:
        out.error(f"No he podido apagar el del {gw_port} ({why}): `tailscale serve --https={gw_port} off`")


def _gateway_id(gw_port: int) -> str | None:
    """Identidad del gateway si responde. Con `--url` el de la CLI; si no, el del puerto dado en este equipo."""
    ctx = click.get_current_context(silent=True)
    obj = ctx.find_root().obj if ctx else None
    return gateway_instance_id(obj["url"] if obj else f"http://127.0.0.1:{gw_port}")


def _tailscale(out: Out, interactive: bool, gw_port: int) -> bool:
    """Activa `tailscale serve` hacia el gateway en el primer puerto libre de SERVE_PORTS. Sin
    terminal (`--answers`) no pregunta: lo que pida al usuario (instalar, permiso, HTTPS, migrar un
    serve antiguo) solo se explica y se sigue. Nunca pisa un handler existente ni ejecuta sudo sin
    que se elija. True si `tailscale serve` queda sirviendo."""
    from fogar_gateway import access as acc
    from fogar_gateway.cli.onboard import _ask, _choose
    from fogar_gateway.cli.service import real_user

    while (status := acc.tailscale_status()) is None or status.get("BackendState") != "Running":
        out.message("Tailscale no está instalado o no está conectado. Instálalo y conéctalo:")
        out.message("  curl -fsSL https://tailscale.com/install.sh | sh", ACCENT)
        out.message("  sudo tailscale up", ACCENT)
        if not interactive or _choose("¿Sigo?", [("Ya está: vuelve a mirar", "retry"),
                                                 ("Seguir sin Tailscale", "skip")]) == "skip":
            return False
    serve = acc.serve_status()
    if serve is None:
        out.message("No puedo leer `tailscale serve status`: no lo toco.")
        return False
    current = acc.serve_https_port(serve, gw_port)
    # Conflicto real (5.2.1): uno ajeno en el puerto del gateway, o el nuestro si no se comprueba que
    # funciona. Con el gateway vivo, tailscaled solo ocupa la IP de la tailnet y arranca bien, pero solo
    # es bueno si su https llega a este gateway (si tailscaled no coge el puerto por IPv4: error TLS).
    iid = _gateway_id(gw_port)
    conflict = acc.serve_port_conflict(serve, gw_port)
    healthy = bool(iid and conflict and conflict[1]
                   and acc.verify(_tailscale_url(status, gw_port), iid)[0] == "ok")
    conflict = acc.serve_port_conflict(serve, gw_port, healthy)
    legacy = current == gw_port and conflict is not None  # el de antes de #470 o uno que no responde
    reason = "y no responde por HTTPS" if iid else "y no puedo comprobar que el gateway esté en marcha"
    if conflict and not conflict[1]:
        out.message(f"El {gw_port} de la tailnet ya sirve {conflict[0]}: puede impedir que el gateway "
                    "arranque tras un restart o un reinicio de la máquina. No lo toco: libéralo tú.")
    if current is not None and not legacy:
        out.message(f"Ya está: {_tailscale_url(status, current)}")
        if conflict and conflict[1]:  # migración a medias: el nuevo activo y el viejo sin apagar
            out.message(f"Queda otro `tailscale serve` en el {gw_port}, el mismo puerto que el gateway, "
                        f"{reason}: tras un reinicio puede no arrancar.")
            if not interactive:
                out.message("Ejecuta `fogar-gw access setup` en una terminal para apagarlo; aquí no lo toco.")
            elif _ask("confirm", f"¿Apago el del {gw_port}?", default=True):
                _disable_old(out, gw_port)
        return True
    if legacy:
        out.message(f"Tu `tailscale serve` está en el {gw_port}, el mismo puerto que el gateway, {reason}: "
                    "tras un reinicio puede no arrancar («address already in use»).")
        if not interactive:
            out.message("Ejecuta `fogar-gw access setup` en una terminal para moverlo; aquí no lo toco.")
            return True
    free = [p for p in SERVE_PORTS if acc.serve_port_owner(serve, p) is None]
    if not free:
        for p in SERVE_PORTS:
            out.message(f"El {p} de la tailnet ya sirve {acc.serve_port_owner(serve, p)}: no lo toco.")
        return legacy
    port = free[0]
    out.message(f"{'Lo muevo' if legacy else 'Activo HTTPS'} a {_tailscale_url(status, port)}; el gateway "
                f"sigue en el {gw_port} (HTTP). Los clientes que usen HTTPS por la tailnet necesitan esa dirección.")
    question = f"¿Lo muevo al {port}?" if legacy else "¿Activo HTTPS con `tailscale serve`?"
    if interactive and not _ask("confirm", question, default=True):
        return legacy
    sudo_done = False
    while True:
        result, detail = enable_serve(port, gw_port)
        if result == "ok":
            out.message(f"Listo: {_tailscale_url(status, port)}")
            if legacy:  # primero el nuevo y luego quitar el viejo: si algo falla, queda alguno
                _disable_old(out, gw_port)
            return True
        if result == "permission":
            user = real_user()
            out.message("Tailscale necesita permiso para que tu usuario lo configure: "
                        f"`sudo tailscale set --operator={user}`")
            if not interactive or sudo_done or _choose(
                    "¿Lo ejecuto?", [("Ejecutarlo ahora", "sudo"), ("Saltar", "skip")]) == "skip":
                return legacy
            sudo_done = True  # un solo reintento tras el sudo
            try:
                subprocess.run(["sudo", "tailscale", "set", f"--operator={user}"],
                               check=False)
            except OSError as e:  # sin sudo: se explica y se sigue
                out.error(f"No he podido ejecutar sudo ({type(e).__name__})")
                return legacy
        elif result == "https_off":
            out.message(f"Activa HTTPS en tu tailnet: {detail}")
            if not interactive or _choose("¿Sigo?", [("Ya lo he activado: reintentar", "retry"),
                                                     ("Saltar", "skip")]) == "skip":
                return legacy
        else:
            out.error(f"No he podido activar `tailscale serve` ({detail})")
            return legacy


def _valid_urls(value: str) -> bool | str:
    from fogar_gateway.access import parse_public_urls

    try:
        return bool(parse_public_urls(value)) or "Es obligatorio."
    except ValueError as e:  # el mensaje fijo de parse_public_urls, sin eco del valor
        return str(e)


def _domain(out: Out, urls: list[str] | None) -> None:
    """Guarda URLs propias en PUBLIC_URLS, unidas a las que ya hay sin duplicar."""
    from fogar_gateway import access as acc
    from fogar_gateway.cli import config as cfg
    from fogar_gateway.cli import serve
    from fogar_gateway.cli.onboard import _ask

    if urls is None:
        raw = _ask("text", "Tu dirección HTTPS (p. ej. https://fogar.example.com)",
                   validate=_valid_urls)
        urls = acc.parse_public_urls(raw)
    out.message(f"Haz que apunte a http://localhost:{serve.PORT}")
    merged = list(dict.fromkeys(acc.configured_public_urls() + urls))
    cfg._apply(out, "PUBLIC_URLS", ",".join(merged))


def access_step(out: Out, answers: Any | None, settings: Any) -> None:
    """«¿Cómo vas a entrar a Fogar?»: casa (siempre), Tailscale y/o dominio propio.
    `answers` es el `access` de `--answers` (ya validado) o None (pregunta)."""
    from fogar_gateway.access import parse_public_urls
    from fogar_gateway.cli import serve

    if answers is not None:
        if answers.tailscale_serve:
            _tailscale(out, False, serve.PORT)
        if answers.public_urls:
            _domain(out, parse_public_urls(",".join(answers.public_urls)))
        return
    from fogar_gateway import access as acc
    from fogar_gateway.cli.onboard import _choose

    # Una sola elección (no casillas): la respuesta dice entera qué se ha elegido. Desde casa
    # se entra siempre; cada opción añade lo de fuera. Por defecto, lo que ya hay.
    ts_on = _serving(serve.PORT)
    dom_on = bool(acc.configured_public_urls())
    current = {(False, False): "lan", (True, False): "tailscale", (False, True): "domain",
               (True, True): "tailscale+domain"}[(ts_on, dom_on)]
    chosen = _choose("¿Desde dónde vas a entrar a Fogar?", ACCESS_OPTIONS, default=current)
    if "tailscale" in chosen and not (ts_on := _tailscale(out, True, serve.PORT)):
        out.warn("Tailscale queda sin activar: `fogar-gw access setup` cuando quieras.")
    if "domain" in chosen:
        _domain(out, None)
    # Lo que queda listo, no lo elegido: Tailscale puede saltarse o fallar, y nada se quita.
    ways = ["desde casa", *(["con Tailscale"] if ts_on else []),
            *(["con tu dominio"] if acc.configured_public_urls() else [])]
    out.ok("Acceso: " + ", ".join(ways[:-1]) + (" y " if len(ways) > 1 else "") + ways[-1] + ".")


def _serving(gw_port: int) -> bool:
    """¿`tailscale serve` ya lleva al gateway? Solo mira; sin Tailscale, False."""
    from fogar_gateway import access as acc

    status = acc.tailscale_status()
    if status is None or status.get("BackendState") != "Running":
        return False
    serve = acc.serve_status()
    return serve is not None and acc.serve_https_port(serve, gw_port) is not None


def _list(ctx: click.Context, out: Out, settings: Any) -> None:
    from fogar_gateway import access as acc
    from fogar_gateway.cli import serve

    iid = gateway_instance_id(ctx.find_root().obj["url"])
    if iid is None:
        out.error("El gateway no responde: no puedo comprobar las vías")
    routes = acc.collect(settings.GATEWAY_HOST, serve.PORT, acc.configured_public_urls(), iid,
                         listening=iid is not None)  # responde: escucha
    if out.as_json:
        out.json({"docker": acc.in_docker(), "routes": [r.as_dict() for r in routes]})
    else:
        show_routes(out, routes)


@click.group(invoke_without_command=True)
@click.pass_context
def access(ctx: click.Context) -> None:
    """Por dónde entrar: la URL del panel y cómo llegar a ella."""
    if ctx.invoked_subcommand is not None:
        return
    from fogar_gateway.cli import config as cfg

    out = Out(ctx.find_root().obj["json"])
    settings, _ = cfg._load_or_fail(out)
    _list(ctx, out, settings)


@access.command()
@click.pass_context
def setup(ctx: click.Context) -> None:
    """Activa HTTPS: Tailscale (en un puerto libre, desde el 8444) o tu dominio."""
    from fogar_gateway.cli import api, output
    from fogar_gateway.cli import config as cfg

    out = Out(ctx.find_root().obj["json"])
    if not output._stdin_isatty():
        raise api.ApiError("`fogar-gw access setup` pregunta y aquí no hay terminal: "
                           "ejecútalo en una.", 1)
    settings, _ = cfg._load_or_fail(out)
    access_step(out, None, settings)
    _list(ctx, out, settings)
