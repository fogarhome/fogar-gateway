"""Vías de acceso al gateway. Solo stdlib arriba: lo importan `core/config.py` y el CLI."""

import http.client
import ipaddress
import json
import logging
import os
import shutil
import socket
import ssl
import subprocess
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# Sin eco del valor: podría llevar usuario:contraseña y los errores acaban en logs.
_MSG = (
    "PUBLIC_URLS: una de las URLs no es válida; usa https://host[:puerto] sin ruta, "
    "parámetros ni usuario"
)


def parse_public_urls(raw: str) -> list[str]:
    """CSV de URLs propias del usuario -> `https://host[:port]/` normalizadas. `ValueError` si alguna no vale."""
    urls: list[str] = []
    for item in (p.strip() for p in raw.split(",")):
        if not item:
            continue
        try:
            u = urlsplit(item)
            host, port = u.hostname, u.port
        except ValueError:
            raise ValueError(_MSG) from None
        if (
            u.scheme != "https"
            or not host
            or u.username is not None
            or u.password is not None
            or u.path not in ("", "/")
            or u.query
            or u.fragment
        ):
            raise ValueError(_MSG)
        host = f"[{host}]" if ":" in host else host
        urls.append(f"https://{host}{f':{port}' if port else ''}/")
    return urls


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None  # el 3xx llega como HTTPError: lo clasificamos nosotros


def _http_error(e: urllib.error.HTTPError) -> tuple[str, str]:
    location = urlsplit(e.headers.get("Location") or "").hostname or ""
    cf_header = any(k.lower().startswith("cf-access") for k in e.headers)
    if (300 <= e.code < 400 and (location == "cloudflareaccess.com" or location.endswith(".cloudflareaccess.com"))) or (
        e.code in (401, 403) and cf_header
    ):
        return "protegida", "cloudflare_access"
    return "inalcanzable", f"http_{e.code}"


def _network_error(e: BaseException) -> str:
    reason = e.reason if isinstance(e, urllib.error.URLError) else e
    if isinstance(reason, ssl.SSLError):
        return "tls"
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, TimeoutError):
        return "timeout"
    return "red"


def verify(url: str, instance_id: str | None, timeout: float = 4.0) -> tuple[str, str]:
    """Comprueba que `url` (raíz con «/» final) llega a ESTE gateway. Nunca lanza por la red."""
    if instance_id is None:
        return "sin_verificar", "gateway_parado"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(f"{url}.well-known/fogar-gateway", timeout=timeout) as r:
            data = json.loads(r.read(65536))
    except urllib.error.HTTPError as e:
        return _http_error(e)
    except ValueError:  # JSON roto o no UTF-8: algo que no es Fogar
        return "inalcanzable", "no_es_fogar"
    except http.client.HTTPException:  # respuesta que no es HTTP válido
        return "inalcanzable", "red"
    except (OSError, urllib.error.URLError) as e:  # frontera de red: DNS, TLS, timeout, conexión
        return "inalcanzable", _network_error(e)
    if not isinstance(data, dict) or data.get("service") != "fogar-gateway":
        return "inalcanzable", "no_es_fogar"
    return ("ok", "") if data.get("instance_id") == instance_id else ("otro_gateway", "")


@dataclass
class Route:
    kind: str  # public | tailscale_https | tailscale | lan
    url: str
    https: bool
    status: str = "sin_verificar"
    detail: str = ""
    recommended: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_ALL_INTERFACES = ("", "0.0.0.0", "::")


def lan_ip() -> str | None:
    """La IP de la LAN: la de la ruta hacia 8.8.8.8 (`connect` en UDP no envía nada); None si
    no hay ruta (una LAN sin salida): mejor decirlo que dar 127.0.0.1."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip: str = s.getsockname()[0]
            return ip
    except OSError:
        return None


def _is_loopback(host: str) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:  # un nombre: se da tal cual
        return False


def lan_route(bind: str, port: int) -> Route | None:
    """La vía por la LAN, o None si el gateway solo escucha en loopback o no hay IP."""
    if _is_loopback(bind):
        return None
    host = lan_ip() if bind in _ALL_INTERFACES else bind
    if not host:
        return None
    host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return Route("lan", f"http://{host}:{port}/", False)


def _tailscale_json(exe: str, *args: str) -> dict[str, Any] | None:
    """`tailscale <args> --json` -> dict; None si no está, falla, tarda más de 3 s o no es JSON."""
    path = shutil.which(exe)
    if path is None:
        return None
    try:
        r = subprocess.run([path, *args, "--json"], timeout=3, capture_output=True, stdin=subprocess.DEVNULL,
                           check=False)
        data = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):  # ValueError: JSON roto o no UTF-8
        return None
    return data if isinstance(data, dict) else None


def tailscale_status(exe: str = "tailscale") -> dict[str, Any] | None:
    return _tailscale_json(exe, "status")


def serve_status(exe: str = "tailscale") -> dict[str, Any] | None:
    return _tailscale_json(exe, "serve", "status")


def _gateway_targets(port: int) -> tuple[str, str]:
    return f"http://127.0.0.1:{port}", f"http://localhost:{port}"


def _serve_scopes(serve: dict[str, Any]) -> list[dict[str, Any]]:
    """El serve de fondo y los de primer plano (`Foreground.*`)."""
    fg = serve.get("Foreground")
    return [serve, *(v for v in fg.values() if isinstance(v, dict))] if isinstance(fg, dict) else [serve]


def serve_https_port(serve: dict[str, Any] | None, port: int) -> int | None:
    """Puerto HTTPS de `tailscale serve` (de fondo o en primer plano) cuyo handler «/» hace proxy a este
    gateway. Si hay varios, gana uno distinto del puerto del gateway (el serve en el 8004 es el antiguo
    de #470)."""
    if not isinstance(serve, dict):
        return None
    targets = _gateway_targets(port)
    found = []
    for scope in _serve_scopes(serve):
        tcp, web = scope.get("TCP"), scope.get("Web")
        if not isinstance(tcp, dict) or not isinstance(web, dict):
            continue
        for hostport, cfg in web.items():
            handlers = cfg.get("Handlers") if isinstance(cfg, dict) else None
            root = handlers.get("/") if isinstance(handlers, dict) else None
            if not isinstance(root, dict) or str(root.get("Proxy", "")).rstrip("/") not in targets:
                continue
            p = str(hostport).rpartition(":")[2]
            listener = tcp.get(p)
            if p.isdigit() and isinstance(listener, dict) and listener.get("HTTPS"):
                found.append(int(p))
    return next((p for p in found if p != port), found[0] if found else None)


def serve_port_owner(serve: dict[str, Any] | None, port: int) -> str | None:
    """Quién sirve un puerto HTTPS de la tailnet, de fondo o en primer plano (`Foreground.*`).

    None si está libre; el destino del handler «/» si se entiende, «otro servicio» si no;
    «desconocido» si no se pudo leer el serve (no se sabe: no se pisa).
    """
    if not isinstance(serve, dict):
        return "desconocido"
    for scope in _serve_scopes(serve):
        tcp, web = scope.get("TCP"), scope.get("Web")
        if not isinstance(tcp, dict) or str(port) not in tcp:
            continue
        for hostport, cfg in (web.items() if isinstance(web, dict) else ()):
            if str(hostport).rpartition(":")[2] != str(port):
                continue
            handlers = cfg.get("Handlers") if isinstance(cfg, dict) else None
            root = handlers.get("/") if isinstance(handlers, dict) else None
            if isinstance(root, dict) and root.get("Proxy"):
                return str(root["Proxy"])
        return "otro servicio"
    return None


def serve_port_conflict(serve: dict[str, Any] | None, port: int,
                        listening: bool = False) -> tuple[str, bool] | None:
    """Si `tailscale serve` ocupa el puerto del gateway de modo que pueda impedirle arrancar (#470):
    (quién, ¿es proxy a este gateway?). tailscaled solo ocupa ese puerto en la IP de la tailnet y el
    gateway escucha en 0.0.0.0, así que un serve nuestro con el gateway ya escuchando no es conflicto
    (5.2.1). Lo es uno ajeno, o uno nuestro si no se sabe que el gateway escucha."""
    owner = serve_port_owner(serve, port) if isinstance(serve, dict) else None
    if owner is None:
        return None
    ours = owner.rstrip("/") in _gateway_targets(port)
    return None if ours and listening else (owner, ours)


def tailscale_routes(bind: str, port: int, exe: str = "tailscale", listening: bool = False) -> list[Route]:
    """`listening`: ¿se sabe que el gateway escucha en `port`? (API: es este proceso; CLI: responde)."""
    status = tailscale_status(exe)
    if not status or status.get("BackendState") != "Running":
        return []
    me = status.get("Self")
    dns = str(me.get("DNSName", "")).rstrip(".") if isinstance(me, dict) else ""
    if not dns:
        return []
    routes: list[Route] = []
    serve = serve_status(exe)
    https_port = serve_https_port(serve, port)
    if https_port and (https_port != port or listening):  # el nuestro en el 8004 con el gateway vivo: normal
        routes.append(Route("tailscale_https", f"https://{dns}{'' if https_port == 443 else f':{https_port}'}/", True))
    if conflict := serve_port_conflict(serve, port, listening):
        # ese puerto de la tailnet habla TLS o es de otro: no se anuncia el http, y se marca el conflicto
        who = "`tailscale serve`" if conflict[1] else conflict[0]
        routes.append(Route("tailscale", f"https://{dns}:{port}/", True, "conflicto",
                            f"{who} ocupa el {port} de la tailnet: puede impedir que el gateway arranque"))
    elif https_port != port and bind in _ALL_INTERFACES:  # solo si escucha en la tailnet: también por HTTP directo
        routes.append(Route("tailscale", f"http://{dns}:{port}/", False))
    return routes


def in_docker(marker: str = "/.dockerenv") -> bool:
    return Path(marker).exists()


def configured_public_urls() -> list[str]:
    """`PUBLIC_URLS` del entorno o, si no está, de `config.env`, leído en cada llamada. Las
    entradas inválidas se descartan una a una: esto nunca lanza."""
    raw = os.environ.get("PUBLIC_URLS")
    if raw is None:
        from dotenv import dotenv_values  # perezoso: el --help del CLI no lo paga

        from fogar_gateway import paths

        try:
            raw = dotenv_values(paths.config_file()).get("PUBLIC_URLS") or ""
        except OSError:  # config.env ilegible: sin vías públicas, no un error
            return []
    urls: list[str] = []
    for item in raw.split(","):
        try:
            urls += parse_public_urls(item)
        except ValueError:
            continue
    return urls


def _rank(r: Route) -> int | None:
    """Rango de recomendación (menor = mejor); None si no se puede recomendar."""
    if r.status in ("inalcanzable", "otro_gateway", "conflicto"):
        return None
    if r.kind == "public":
        return 0 if r.status == "ok" else 1 if r.status == "protegida" else None
    return {"tailscale_https": 2, "tailscale": 3, "lan": 4}.get(r.kind)


def recommend(routes: list[Route]) -> list[Route]:
    """Recomendables primero por rango (orden estable), el resto detrás; marca la primera."""
    good = sorted((r for r in routes if _rank(r) is not None), key=lambda r: _rank(r) or 0)
    rest = [r for r in routes if _rank(r) is None]
    for r in good:
        r.recommended = False
    for r in rest:
        r.recommended = False
    if good:
        good[0].recommended = True
    return good + rest


def _verify_route(r: Route, instance_id: str | None) -> None:
    try:
        r.status, r.detail = verify(r.url, instance_id)
    except Exception as e:  # noqa: BLE001 — frontera: una vía rota no debe tumbar el resto
        log.warning("access: verify falló kind=%s error=%s", r.kind, type(e).__name__)
        r.status, r.detail = "inalcanzable", "red"


def collect(
    bind: str,
    port: int,
    public_urls: list[str],
    instance_id: str | None,
    docker: bool | None = None,
    exe: str = "tailscale",
    listening: bool = False,
) -> list[Route]:
    """Todas las vías, verificadas en paralelo (la LAN no) y ordenadas por `recommend`."""
    routes = [Route("public", u, True) for u in public_urls]
    lan: Route | None = None
    if not (in_docker() if docker is None else docker):
        routes += tailscale_routes(bind, port, exe, listening)
        lan = lan_route(bind, port)
    for r in routes:
        if instance_id is None and r.status == "ok":  # sin identidad no hay con qué confiar
            r.status = "sin_verificar"
    pending = [r for r in routes if r.status == "sin_verificar"]
    if pending:
        with ThreadPoolExecutor(max_workers=len(pending)) as ex:
            for _ in ex.map(lambda r: _verify_route(r, instance_id), pending):
                pass
    if lan:
        routes.append(lan)
    return recommend(routes)
