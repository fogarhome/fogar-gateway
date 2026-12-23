"""Vista previa de los enlaces del chat (pieza 1 de la UI del chat, 2026-12-07).

Solo PR e issues de GitHub públicos: `https://github.com/<owner>/<repo>/(pull|issues)/<n>`. Lo
demás no sale a la red (`None`), así que la ruta no sirve para pedir URLs arbitrarias (SSRF).

- La URL de la API se **construye** con las piezas validadas, nunca se reenvía la de entrada:
  `GET https://api.github.com/repos/<owner>/<repo>/issues/<n>`, que para una PR ya trae `draft` y
  `pull_request.merged_at` (una sola llamada para los dos tipos).
- Sin token y con `trust_env=False` (ni proxies ni `.netrc` del entorno: un `.netrc` con token
  enseñaría repos privados), `TIMEOUT_S` y como mucho `MAX_BYTES`. Las redirecciones no se siguen,
  salvo una: la de un repo renombrado, a `api.github.com/repositories/<id>/issues/<n>` con el mismo
  `n`. También se reconstruye con las piezas validadas.
- Caché en memoria por `owner/repo#n` (minúsculas) de `TTL_S`, también para los fallos: sin token
  GitHub da 60 peticiones/hora. Dos peticiones iguales a la vez comparten la consulta. Como mucho
  `MAX_ENTRIES`; sale la más antigua.
- Cuota: sin token GitHub da 60 peticiones/hora por IP, compartidas con `plugin_updates`. Con un
  403/429, o si quedan `RESERVE` o menos (`X-RateLimit-Remaining`), no se sale a la red hasta
  `X-RateLimit-Reset` (entre 1 min y 1 h); como mucho `CONCURRENCY` consultas a la vez.
- Repo privado, inexistente, límite, error o plazo: `None` («sin vista previa»), sin distinguir.
- El título se limpia (controles, bidi e invisibles) y se corta a `TITLE_MAX`.

Ni la URL ni el título van a los logs: solo el resultado.
"""

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from fogar_gateway._version import __version__
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.text import clean_display

logger = logging.getLogger(__name__)

TTL_S = 300.0
TIMEOUT_S = 5.0
MAX_BYTES = 1024 * 1024
MAX_ENTRIES = 512
TITLE_MAX = 200
URL_MAX = 2048
CONCURRENCY = 4
RESERVE = 10  # lo que se deja de la cuota para las versiones del plugin
PAUSE_MIN_S, PAUSE_MAX_S, PAUSE_DEFAULT_S = 60.0, 3600.0, 600.0

# Usuario u organización de GitHub (39 caracteres como mucho) y repo; `n` hasta 9 cifras. Detrás,
# solo `/files`, `/commits` o `/checks` de una PR, y la consulta o el ancla, que se ignoran.
_GITHUB = re.compile(
    r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})"
    r"/(pull|issues)/([1-9][0-9]{0,8})(?:/(?:files|commits|checks))?/?(?:[?#][^\s]*)?",
    re.ASCII,
)
# A dónde manda GitHub cuando el repo cambió de nombre: su id, que no cambia.
_MOVED = re.compile(r"https://api\.github\.com/repositories/([1-9][0-9]{0,18})/issues/([1-9][0-9]{0,8})", re.ASCII)
State = Literal["open", "draft", "merged", "closed"]
Outcome = Literal["ok", "unsupported", "not_found", "limited", "error"]


@dataclass(frozen=True)
class GithubRef:
    owner: str
    repo: str
    number: int

    @property
    def key(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}".lower()


def parse_github(url: str) -> GithubRef | None:
    """La PR o issue de una URL de github.com, o None si no es exactamente eso."""
    if len(url) > URL_MAX:
        return None
    m = _GITHUB.fullmatch(url)
    if m is None or m.group(2) in {".", ".."}:
        return None
    return GithubRef(m.group(1), m.group(2), int(m.group(4)))


def moved_url(ref: GithubRef, location: str) -> str | None:
    """La URL de la misma PR o issue en su repo renombrado, o None si la redirección es otra cosa."""
    m = _MOVED.fullmatch(location)
    if m is None or int(m.group(2)) != ref.number:
        return None
    return f"https://api.github.com/repositories/{m.group(1)}/issues/{ref.number}"


def clean_title(value: str) -> str:
    return clean_display(value, TITLE_MAX)


def summary(ref: GithubRef, data: object) -> dict[str, Any] | None:
    """Lo que ve el panel, de la respuesta de `/issues/<n>`; None si no tiene la forma esperada."""
    if not isinstance(data, dict):
        return None
    title, state, pr = data.get("title"), data.get("state"), data.get("pull_request")
    if not isinstance(title, str) or state not in ("open", "closed"):
        return None
    if pr is not None and not isinstance(pr, dict):
        return None
    shown: State = state
    if pr is not None:
        if pr.get("merged_at"):
            shown = "merged"
        elif state == "open" and data.get("draft") is True:
            shown = "draft"
    return {
        "kind": "pr" if pr is not None else "issue",
        "repo": f"{ref.owner}/{ref.repo}",
        "number": ref.number,
        "title": clean_title(title),
        "state": shown,
    }


class _TooLarge(Exception):
    pass


class LinkPreviews:
    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._slots = asyncio.Semaphore(CONCURRENCY)
        self._paused_until = 0.0
        self._cache: OrderedDict[str, tuple[float, asyncio.Task[dict[str, Any] | None]]] = (
            OrderedDict()
        )

    async def preview(self, url: str) -> dict[str, Any] | None:
        ref = parse_github(url)
        if ref is None:
            logger.debug("links: outcome=unsupported")
            return None
        now = self._clock()
        hit = self._cache.get(ref.key)
        if hit is not None and hit[0] > now:
            task = hit[1]
        else:
            task = asyncio.create_task(self._fetch(ref), name="link-preview")
            self._cache[ref.key] = (now + TTL_S, task)
            self._cache.move_to_end(ref.key)
            while len(self._cache) > MAX_ENTRIES:
                self._cache.popitem(last=False)
        # `shield`: si quien pregunta se va, la consulta sigue para los demás y para la caché.
        return await asyncio.shield(task)

    async def _fetch(self, ref: GithubRef) -> dict[str, Any] | None:
        outcome: Outcome = "error"
        result: dict[str, Any] | None = None
        try:
            async with self._slots:
                if self._clock() < self._paused_until:
                    logger.info("links: outcome=limited (en pausa)")
                    return None
                async with asyncio.timeout(TIMEOUT_S):
                    status, headers, body = await self._get(
                        f"https://api.github.com/repos/{ref.owner}/{ref.repo}/issues/{ref.number}"
                    )
                    moved = moved_url(ref, headers.get("location", "")) if status == 301 else None
                    if moved is not None:
                        status, headers, body = await self._get(moved)
            self._watch_quota(status, headers)
            if status == 200:
                result = summary(ref, json.loads(body))
                outcome = "ok" if result is not None else "error"
            elif status in (404, 410, 301, 302, 307, 308):
                outcome = "not_found"  # privado, borrado u otra redirección
            elif status in (403, 429):
                outcome = "limited"
        except (TimeoutError, httpx.HTTPError, ValueError, RecursionError, _TooLarge) as e:
            logger.info("links: GitHub no respondió (%s)", describe_error(e))
        except Exception as e:  # noqa: BLE001 — frontera: un fallo nunca rompe el chat
            logger.warning("links: fallo inesperado (%s)", describe_error(e))
        logger.info("links: outcome=%s", outcome)
        return result

    def _watch_quota(self, status: int, headers: httpx.Headers) -> None:
        remaining = headers.get("x-ratelimit-remaining", "")
        low = remaining.isdigit() and int(remaining) <= RESERVE
        if status not in (403, 429) and not low:
            return
        reset = headers.get("x-ratelimit-reset", "")
        pause = float(reset) - time.time() if reset.isdigit() else PAUSE_DEFAULT_S
        self._paused_until = self._clock() + min(max(pause, PAUSE_MIN_S), PAUSE_MAX_S)
        logger.warning("links: cuota de GitHub baja, sin tarjetas %.0f s", self._paused_until - self._clock())

    async def _get(self, url: str) -> tuple[int, httpx.Headers, bytes]:
        headers = {
            "User-Agent": f"fogar-gateway/{__version__}",
            "Accept": "application/vnd.github+json",
        }
        async with (
            httpx.AsyncClient(
                transport=self._transport,
                timeout=TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                headers=headers,
            ) as client,
            client.stream("GET", url) as resp,
        ):
            if resp.status_code != 200:
                return resp.status_code, resp.headers, b""
            declared = resp.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_BYTES:
                raise _TooLarge
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise _TooLarge
            return 200, resp.headers, bytes(body)
