"""
api.py
~~~~~~
Cliente de /admin para la CLI, con urllib (sin httpx ni pydantic: arranque rápido).
Los errores salen como ApiError con el código de salida de la spec: 1 error,
2 uso incorrecto (422), 3 gateway inalcanzable.
"""

import http.client
import json
import os
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import click

from fogar_gateway import paths

TIMEOUT_S = 5.0


# Códigos estables de /admin (M20) en castellano; el resto sale tal cual.
CODES = {
    "user_leaving": "Está de baja: antes hay que recuperarla (`fogar-gw users recover`).",
    "too_late": "Ya ha pasado el plazo para recuperarla.",
    "last_owner": "Es el último dueño activo: el hogar siempre tiene uno. Haz dueño a otra "
                  "persona antes.",
    "beyond_you": "Puede algo que tú no: que lo haga un dueño u otro administrador.",
    "permissions_not_yours": "Incluye permisos que tú no tienes.",
    "role_not_allowed": "Tu rol no te deja hacer eso.",
    "role_changed": "Alguien acaba de cambiar ese rol. Míralo y prueba otra vez.",
    "role_fixed": "El rol de dueño no se cambia.",
    "role_name_fixed": "A un rol de serie no se le cambia el nombre.",
    "role_name_taken": "Ya hay un rol con ese nombre.",
    "role_in_use": "Hay gente con ese rol: pásala antes a otro.",
    "role_not_found": "Ese rol ya no existe.",
    "invalid_permissions": "Algún permiso no existe o le falta el que necesita: `fogar-gw roles permissions`.",
    "too_many_roles": "Hay demasiados roles: borra alguno que no uses.",
    "device_changed": "Alguien acaba de cambiar ese aparato. Míralo y prueba otra vez.",
    "own_role": "Tu propio rol lo cambia otra persona.",
    "owner_only": "Eso solo lo puede hacer un dueño.",
    "username_taken": "Ese nombre de usuario ya existe.",
    "agent_required": "Con agentes limitados, di también cuál la atiende (--agent).",
    "choose_agents": "Deja de ser dueño: di qué agentes puede usar (--allow-agent AGENT o --all-agents).",
    "agent_not_allowed": "El agente que la atiende tiene que ser uno de los que puede usar.",
    "agent_is_personal": "Ese agente es de otra persona: no se puede dar a nadie más.",
    "agent_name_taken": "Ya hay un agente con ese nombre en OpenClaw: elige otro con --agent.",
    "model_not_found": "OpenClaw no usa ese modelo.",
    "own_agent_only": "Tiene un agente propio sin terminal: no puede usar además otros.",
    "owner_has_all_agents": "Un dueño tiene todos los agentes: no se le pueden limitar.",
    "user_required": "Hace falta una persona con sesión, no la máquina.",
    "audit_unavailable": "El gateway no puede apuntarlo en la auditoría, así que no lo hace.",
    "confirmation_required": "Hace falta confirmarlo.",
    # El plugin Fogar (`fogar-gw plugin`).
    "unknown_version": "Esa versión no está entre las publicadas del plugin Fogar: "
                       "`fogar-gw plugin check`.",
    "install_in_progress": "Ya hay una instalación del plugin Fogar en curso.",
    "cannot_install": "Desde aquí no se puede instalar el plugin Fogar: `fogar-gw plugin check` "
                      "dice por qué y cómo hacerlo a mano.",
}


class ApiError(click.ClickException):
    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code  # type: ignore[misc]  # click lo lee de la instancia


def read_env_file(path: Path) -> dict[str, str]:
    """config.env como lo lee el gateway (python-dotenv; claves sin distinguir mayúsculas)."""
    from dotenv import dotenv_values  # perezoso: --help < 150 ms

    try:
        values = dotenv_values(path)
    except (OSError, UnicodeDecodeError) as e:
        raise ApiError(f"No se puede leer {path} ({type(e).__name__}); revisa sus permisos.") from None
    # Una clave sin `=` da None: como si no estuviera.
    return {k.upper(): v for k, v in values.items() if v is not None}


def resolve_token(explicit: str | None) -> str:
    """--token / FOGAR_GW_TOKEN (ya en `explicit`), ADMIN_TOKEN y <base>/config.env."""
    if explicit:
        return explicit
    # Sin distinguir mayúsculas, como Settings; vacío cuenta como no puesto.
    env = next((v for k, v in os.environ.items() if k.upper() == "ADMIN_TOKEN" and v), None)
    if env:
        return env
    config = paths.config_file()
    if config.is_file():
        token = read_env_file(config).get("ADMIN_TOKEN")
        if token:
            return token
    raise ApiError(
        "Falta el token de administración: define la variable FOGAR_GW_TOKEN (o --token).", 2
    )


def _detail(err: urllib.error.HTTPError) -> Any:
    try:
        return json.loads(err.read()).get("detail")
    except (ValueError, AttributeError):
        return None


def _validation_message(detail: Any) -> str:
    # Solo campo y mensaje: el `input` de pydantic llevaría el valor (p. ej. una clave).
    if not isinstance(detail, list):
        return str(detail or "Datos no válidos.")
    parts = []
    for item in detail:
        if not isinstance(item, dict):
            parts.append("petición: no válida")
            continue
        loc = [str(p) for p in item.get("loc", []) if p != "body"]
        parts.append(f"{'.'.join(loc) or 'petición'}: {item.get('msg', 'no válido')}")
    return "Datos no válidos: " + "; ".join(parts)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Una redirección (p. ej. el login de Cloudflare Access) no debe llevarse el token.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# Sin los proxies del entorno: el token solo va al gateway, nunca a un proxy por el camino.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class Api:
    def __init__(self, url: str, token: str, timeout: float = TIMEOUT_S) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(
        self, method: str, path: str, body: Any = None, accept: tuple[int, ...] = ()
    ) -> Any:
        """`accept`: códigos de error cuyo cuerpo JSON se devuelve (p. ej. el 503 de /ready)."""
        data = None if body is None else json.dumps(body).encode()
        try:
            req = urllib.request.Request(self.url + path, data=data, method=method)
        except ValueError:
            raise ApiError(f"«{self.url}» no es una dirección válida; revisa --url.", 2) from None
        req.add_unredirected_header("X-Admin-Token", self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        host = urlsplit(self.url).netloc
        unreachable = ApiError(
            f"El gateway no responde en {host}. ¿Está arrancado? Prueba `fogar-gw doctor`.", 3
        )
        # shortcut: el plazo total cubre la lectura del cuerpo; conectar y las cabeceras van
        # con el tiempo por operación de urllib. Basta para un gateway local.
        deadline = time.monotonic() + self.timeout
        try:
            with _OPENER.open(req, timeout=self.timeout) as resp:
                chunks = []
                while chunk := resp.read1(65536):
                    chunks.append(chunk)
                    if time.monotonic() > deadline:
                        raise unreachable
                raw = b"".join(chunks)
        except urllib.error.HTTPError as e:
            if e.code in accept:
                try:
                    return json.loads(e.read())
                except ValueError:
                    raise ApiError(f"Respuesta {e.code} sin JSON de {host}.") from None
            raise self._http_error(e) from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError):
                raise ApiError(f"Error TLS al hablar con {host}; ¿es http y no https?") from None
            raise unreachable from None
        except http.client.HTTPException:
            raise ApiError(f"Respuesta incompleta de {host}.") from None
        except (TimeoutError, OSError):
            raise unreachable from None
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            raise ApiError(
                f"La respuesta de {self.url} no es del gateway (no es JSON); revisa --url."
            ) from None

    @staticmethod
    def _http_error(e: urllib.error.HTTPError) -> ApiError:
        if 300 <= e.code < 400:
            return ApiError("El gateway ha redirigido la petición; revisa --url.")
        if e.code == 401:
            return ApiError("El token de administración no es válido.")
        detail = _detail(e)
        # Un código estable viene como texto o, en las rutas más nuevas, como `{"code": …}`.
        code = detail.get("code") if isinstance(detail, dict) else detail
        if str(code) in CODES:
            return ApiError(CODES[str(code)], 2 if e.code == 422 else 1)
        if e.code == 422:
            return ApiError(_validation_message(detail), 2)
        if e.code >= 500:
            return ApiError(f"Error del gateway ({e.code}).")
        return ApiError(str(code or f"Error {e.code}."))


def from_context(ctx: click.Context) -> Api:
    obj = ctx.find_root().obj
    return Api(obj["url"], resolve_token(obj["token"]))
