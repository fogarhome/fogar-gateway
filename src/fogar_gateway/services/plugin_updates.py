"""Las versiones del plugin «Fogar» de OpenClaw y su instalación desde el gateway.

La lista sale de las GitHub Releases de `fogarhome/fogar-openclaw` (`REPO`, fijo en el código,
API pública sin token): cada versión `X.Y.Z` de una release publicada (ni borrador ni
pre-release) con sus dos ficheros, `fogarhome-openclaw-plugin-fogar-X.Y.Z.tgz` y `SHA256SUMS`,
servidos desde `github.com/<REPO>/releases/download/`. Caché de `CACHE_S` (6 h), «comprobar
ahora» como mucho cada `CHECK_MIN_S` (1 min), `TIMEOUT_S` (10 s); si GitHub falla queda lo que
hubiera con su `checked_at` y un aviso.

Instalar solo acepta una **versión** de esa lista (nunca una URL ni una ruta: lo demás es
`unknown_version` sin tocar la red). El trabajo va en segundo plano, uno cada vez y en memoria
(`installing` → `done` | `failed` + `reason`): descarga los dos ficheros (≤ `MAX_BYTES`, solo
`github.com` y `*.githubusercontent.com`, también en cada redirección), comprueba el sha256 con la
línea de `SHA256SUMS`, lo escribe en un directorio temporal nuevo y ejecuta
`<openclaw> plugins install npm-pack:<tgz> --force` sin shell y con plazo. Después, un
`fogar.hello` (que reenvía el catálogo) cada `HELLO_RETRY_S` (6 s) hasta `HELLO_TRIES` (15) veces,
unos 90 s, porque OpenClaw tarda hasta ~60 s en recargar el plugin: `done` en cuanto contesta la
versión pedida, `not_applied` si no llega.

`SHA256SUMS` garantiza la integridad de la descarga, no su autenticidad: viene de la misma release,
así que quien pueda publicar releases en `fogarhome/fogar-openclaw` controla lo que se instala.

OpenClaw pide aceptar las capacidades nuevas de un paquete (`CONSENT_MARK` en su salida, sin decir
cuáles): el trabajo acaba en `consent_required` con lo que declara el manifiesto del paquete y no
tiene el plugin instalado (`package_surface`). Solo otro `install` con `accept_capabilities` añade
`--accept-capabilities`, y solo si es el mismo paquete (sha256) que se enseñó.

Solo se instala con OpenClaw en esta máquina (`OPENCLAW_HOST` loopback) y su comando a mano
(`OPENCLAW_BIN`, `openclaw` del PATH o el launcher de la instalación local). De la salida del
comando no se guarda nada: el código de salida y un motivo estable (`CONSENT_MARK` se busca en ella
y se tira).
"""

import asyncio
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import signal
import tarfile
import tempfile
import time
import zlib
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from fogar_gateway._version import __version__
from fogar_gateway.cli.tools import version_key  # solo stdlib: la CLI y el gateway comparan igual
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.teardown import Teardown

logger = logging.getLogger(__name__)

REPO = "fogarhome/fogar-openclaw"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
_DOWNLOAD_PREFIX = f"/{REPO}/releases/download/"
SUMS_NAME = "SHA256SUMS"
CACHE_S = 6 * 3600.0
CHECK_MIN_S = 60.0
TIMEOUT_S = 10.0
DOWNLOAD_TIMEOUT_S = 60.0  # los dos ficheros juntos
MAX_BYTES = 5 * 1024 * 1024
MAX_LIST_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_NOTES = 8000
INSTALL_TIMEOUT_S = 300.0
# ~90 s: OpenClaw drena el plugin hasta 60 s al recargarlo (esperas de 25 s incluidas).
HELLO_TRIES = 15
HELLO_RETRY_S = 6.0
FIRST_CHECK_S = 60.0  # la primera consulta del bucle, ya con el gateway en marcha
LAUNCHER = Path(".openclaw/git-install/openclaw-launcher.mjs")  # bajo el HOME
# Lo único del entorno del gateway que ve OpenClaw: nada de ADMIN_TOKEN, OPENCLAW_TOKEN ni claves.
CHILD_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "USER", "TMPDIR", "XDG_RUNTIME_DIR")

VERSION = re.compile(r"\d{1,6}\.\d{1,6}\.\d{1,6}", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)

CONSENT_MARK = "requires capability consent"  # OpenClaw 2026.12.18, al negarse sin terminal
ACCEPT_FLAG = "--accept-capabilities"
MAX_OUTPUT = 64 * 1024
MAX_MANIFEST = 256 * 1024
_TOOL = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)
# Las claves del manifiesto que no dan ninguna capacidad (`contracts` se mira por dentro).
_PLAIN_KEYS = frozenset({
    "id", "name", "description", "version", "configSchema", "activation", "reload", "skills",
    "contracts",
})

INSTALLING = "installing"
DONE = "done"
FAILED = "failed"


def package_name(version: str) -> str:
    return f"fogarhome-openclaw-plugin-fogar-{version}.tgz"


class PluginUpdateError(Exception):
    """Un `install` que no empieza; `code` es el de la API."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Refused(Exception):
    """Una URL fuera de los dominios de GitHub, o demasiadas redirecciones."""


class _TooLarge(Exception):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    published_at: str | None
    notes: str
    package_url: str
    sums_url: str

    def public(self) -> dict[str, Any]:
        return {"version": self.version, "published_at": self.published_at, "notes": self.notes}


def _official(url: object, tag: str, name: str) -> bool:
    """Exactamente el fichero `name` de la release `tag` de `REPO` en github.com (lo que da
    `browser_download_url`); `tag` ya es `vX.Y.Z` o `X.Y.Z`, así que no cabe un `..`."""
    return url == f"https://github.com{_DOWNLOAD_PREFIX}{tag}/{name}"


def _trusted(url: str, *, api: bool) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username is not None:
        return False
    if api:
        return host == "api.github.com"
    return host == "github.com" or host.endswith(".githubusercontent.com")


def parse_releases(payload: object) -> list[Release]:
    """Las versiones válidas de la respuesta de GitHub, la más alta primero. ValueError si la
    respuesta no es una lista; una release que no encaja se salta sin más."""
    if not isinstance(payload, list):
        raise ValueError("releases: no es una lista")
    found: dict[str, Release] = {}
    for raw in payload:
        if not isinstance(raw, dict) or raw.get("draft") is not False or raw.get("prerelease"):
            continue
        tag = raw.get("tag_name")
        if not isinstance(tag, str) or not VERSION.fullmatch(version := tag.removeprefix("v")):
            continue
        assets = raw.get("assets")
        urls = {
            a.get("name"): a.get("browser_download_url")
            for a in (assets if isinstance(assets, list) else [])
            if isinstance(a, dict)
        }
        package, sums = urls.get(package_name(version)), urls.get(SUMS_NAME)
        if not (_official(package, tag, package_name(version)) and _official(sums, tag, SUMS_NAME)):
            continue
        notes = raw.get("body")
        published = raw.get("published_at")
        found[version] = Release(
            version=version,
            published_at=published if isinstance(published, str) else None,
            notes=notes[:MAX_NOTES] if isinstance(notes, str) else "",
            package_url=str(package),
            sums_url=str(sums),
        )
    return sorted(found.values(), key=lambda r: version_key(r.version), reverse=True)


def expected_sha256(sums: bytes, name: str) -> str | None:
    """La suma de `name` en un `SHA256SUMS` (`<hex>  <nombre>`, `*` de modo binario incluido)."""
    for line in sums.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].removeprefix("*") == name:
            digest = parts[0].lower()
            return digest if _SHA256.fullmatch(digest) else None
    return None


def package_surface(package: bytes, installed: Collection[str]) -> dict[str, list[str]] | None:
    """Lo que declara el paquete y no tiene el plugin instalado: `tools` (nombres) y `other` (las
    demás claves del manifiesto con algo dentro, o lo que no se entiende). None si no se puede leer."""
    try:
        with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as tar:
            member = tar.extractfile("package/openclaw.plugin.json")
            manifest = json.loads(member.read(MAX_MANIFEST)) if member else None
    except (tarfile.TarError, zlib.error, OSError, EOFError, KeyError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    contracts = manifest.get("contracts", {})
    other = {k for k, v in manifest.items() if v and k not in _PLAIN_KEYS}
    tools: list[Any] = []
    if isinstance(contracts, dict):
        other |= {f"contracts.{k}" for k, v in contracts.items() if v and k != "tools"}
        declared = contracts.get("tools", [])
        tools = declared if isinstance(declared, list) else [declared]
    else:
        other.add("contracts")
    names = {t for t in tools if isinstance(t, str) and _TOOL.fullmatch(t)}
    if len(names) < len(tools):
        other.add("contracts.tools")  # repetidas o con una forma rara: que se vea
    return {
        "tools": sorted(names - set(installed)),
        "other": sorted(k if _TOOL.fullmatch(k) else "?" for k in other),
    }


def _loopback(host: str) -> bool:
    host = host.strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def openclaw_command(host: str, binary: str, home: Path | None = None) -> tuple[list[str] | None, str | None]:
    """`(argv, None)` para lanzar OpenClaw desde aquí, o `(None, motivo)`: `remote_orchestrator`
    (OpenClaw en otra máquina) u `openclaw_not_found`."""
    if not _loopback(host):
        return None, "remote_orchestrator"
    if binary:
        path = Path(binary)
        ok = path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
        return ([str(path)], None) if ok else (None, "openclaw_not_found")
    if found := shutil.which("openclaw"):
        return [found], None
    launcher = (home or Path.home()) / LAUNCHER
    node = shutil.which("node")
    if node and launcher.is_file():
        return [node, str(launcher)], None
    return None, "openclaw_not_found"


def settings_command() -> tuple[list[str] | None, str | None]:
    from fogar_gateway.core.config import settings

    return openclaw_command(settings.OPENCLAW_HOST, settings.OPENCLAW_BIN)


async def run_command(argv: list[str], timeout: float) -> tuple[int | None, str]:
    """El código de salida, o None si pasó el plazo (se mata su grupo), y el final de lo que
    escribió: solo para buscar `CONSENT_MARK`, nunca a un log ni a la API (puede traer rutas y datos
    de la máquina). Sin shell. Del entorno, solo `CHILD_ENV`."""
    # Un fichero anónimo y no una tubería: un nieto que la heredase dejaría la lectura esperando.
    with tempfile.TemporaryFile() as out:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env={k: v for k in CHILD_ENV if (v := os.environ.get(k)) is not None},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=out,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,  # el launcher lanza otro node: el plazo mata a los dos
        )
        code: int | None = None
        try:
            code = await asyncio.wait_for(proc.wait(), timeout)
        except TimeoutError:
            logger.debug("plugin: OpenClaw pasó el plazo")
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    logger.debug("plugin: el grupo de OpenClaw ya había acabado")
        out.seek(max(0, out.seek(0, os.SEEK_END) - MAX_OUTPUT))
        return code, out.read().decode("utf-8", "replace")


class PluginUpdates:
    def __init__(
        self,
        installed: Callable[[], str | None],
        hello: Callable[[], Awaitable[str | None]],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        command: Callable[[], tuple[list[str] | None, str | None]] = settings_command,
        run: Callable[[list[str], float], Awaitable[tuple[int | None, str]]] = run_command,
        tools: Callable[[], Collection[str]] = tuple,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._installed = installed
        self._hello = hello  # otro `fogar.hello`: la versión que contesta (y reenvía el catálogo)
        self._transport = transport
        self._command = command
        self._run = run
        self._tools = tools  # las herramientas que conoce el plugin instalado
        self._clock = clock
        self._now = now
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._releases: list[Release] = []
        self._checked_at: datetime | None = None
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._forced_at: float | None = None
        self._warning: str | None = None
        self._shown: str | None = None  # sha256 del paquete cuyas capacidades se enseñaron
        self._job: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None

    # --- lo que ven los demás --------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """Para `/system/state` (`tools`): la última versión que se conoce y el trabajo, sin red."""
        return {"latest": self._latest(), "job": self._job_view()}

    async def overview(self, force: bool = False) -> dict[str, Any]:
        await self._refresh(force)
        argv, reason = self._command()
        body: dict[str, Any] = {
            "installed": self._installed(),
            "latest": self._latest(),
            "available": [r.public() for r in self._releases],
            "can_install": argv is not None,
            "job": self._job_view(),
            "checked_at": self._checked_at.isoformat() if self._checked_at else None,
        }
        if reason:
            body["reason"] = reason
        if self._warning:
            body["warning"] = self._warning
        return body

    def _latest(self) -> str | None:
        return self._releases[0].version if self._releases else None

    def _job_view(self) -> dict[str, Any] | None:
        return dict(self._job) if self._job else None

    def _busy(self) -> bool:
        return self._job is not None and self._job["status"] == INSTALLING

    # --- la lista de GitHub ----------------------------------------------------------------

    def _stale(self, now: float) -> bool:
        expired = self._fetched_at is None or now - self._fetched_at >= CACHE_S
        # Tras un fallo no se vuelve a preguntar en cada GET: como mucho una vez por minuto.
        return expired and (self._attempted_at is None or now - self._attempted_at >= CHECK_MIN_S)

    async def _refresh(self, force: bool) -> None:
        async with self._lock:
            now = self._clock()
            if force:
                if self._forced_at is not None and now - self._forced_at < CHECK_MIN_S:
                    return  # «comprobar ahora» repetido: lo que ya hay
                self._forced_at = now
            elif not self._stale(now):
                return
            self._attempted_at = now
            try:
                async with asyncio.timeout(TIMEOUT_S):
                    raw = await self._get(RELEASES_URL, MAX_LIST_BYTES, api=True)
                releases = parse_releases(json.loads(raw))
            except (
                TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, _Refused, _TooLarge
            ) as e:
                logger.warning("plugin: no se pudo leer la lista de GitHub (%s)", describe_error(e))
                self._warning = "github_unavailable"
                return
            self._releases = releases
            self._checked_at = self._now()
            self._fetched_at = now
            self._warning = None
            logger.info("plugin: %d versiones publicadas, la última %s", len(releases), self._latest())

    async def refresh_loop(self) -> None:
        """Mantiene la lista al día para los avisos de `status`, `doctor` y el panel."""
        await self._sleep(FIRST_CHECK_S)
        while True:
            try:
                await self._refresh(False)
            except Exception as e:  # noqa: BLE001 — frontera: un fallo no debe matar los avisos
                logger.error("plugin: la comprobación periódica falló (%s)", describe_error(e))
            await self._sleep(CACHE_S)

    async def _get(self, url: str, limit: int, *, api: bool = False) -> bytes:
        headers = {"User-Agent": f"fogar-gateway/{__version__}"}
        if api:
            headers["Accept"] = "application/vnd.github+json"
        async with httpx.AsyncClient(
            transport=self._transport, timeout=TIMEOUT_S, follow_redirects=False, headers=headers
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                if not _trusted(url, api=api):
                    raise _Refused
                async with client.stream("GET", url) as resp:
                    if resp.is_redirect:
                        url = urljoin(url, resp.headers.get("location", ""))
                        continue
                    resp.raise_for_status()
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > limit:
                        raise _TooLarge
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > limit:
                            raise _TooLarge
                    return bytes(body)
        raise _Refused  # demasiadas redirecciones

    # --- instalar --------------------------------------------------------------------------

    async def install(
        self, version: object, audit: Callable[[], Awaitable[None]], *,
        accept_capabilities: bool = False,
    ) -> dict[str, Any]:
        """Empieza a instalar `version` (de la lista oficial) en segundo plano y devuelve el
        trabajo. `audit` se espera justo antes de empezar: si falla, no se instala nada.
        `accept_capabilities`: acepta las que enseñó un `consent_required` de este mismo paquete.
        `PluginUpdateError`: `cannot_install`, `install_in_progress`, `unknown_version`."""
        argv, _ = self._command()
        if argv is None:
            raise PluginUpdateError("cannot_install")
        if self._busy():
            raise PluginUpdateError("install_in_progress")
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise PluginUpdateError("unknown_version")  # una URL o una ruta: ni se busca
        await self._refresh(False)
        release = next((r for r in self._releases if r.version == version), None)
        if release is None:
            raise PluginUpdateError("unknown_version")
        if self._busy():  # otra petición empezó mientras se leía la lista
            raise PluginUpdateError("install_in_progress")
        previous = self._job
        self._job = {"version": version, "status": INSTALLING, "started_at": self._now().isoformat()}
        try:
            await audit()
        except BaseException:
            self._job = previous
            raise
        self._task = asyncio.create_task(
            self._run_job(release, argv, accept_capabilities), name="plugin-install"
        )
        return dict(self._job)

    async def _run_job(self, release: Release, argv: list[str], accept: bool) -> None:
        started = self._clock()
        logger.info("plugin: instalando %s", release.version)
        try:
            reason = await self._install(release, argv, accept)
        except Exception as e:  # noqa: BLE001 — frontera: el trabajo acaba con su motivo
            logger.error("plugin: la instalación falló (%s)", describe_error(e))
            reason = "internal_error"
        assert self._job is not None
        self._job = {
            **self._job,
            "status": DONE if reason is None else FAILED,
            **({"reason": reason} if reason else {}),
            "finished_at": self._now().isoformat(),
        }
        logger.info(
            "plugin: instalación de %s → %s%s en %.1f s",
            release.version, self._job["status"], f" ({reason})" if reason else "",
            self._clock() - started,
        )

    async def _install(self, release: Release, argv: list[str], accept: bool) -> str | None:
        name = package_name(release.version)
        try:
            async with asyncio.timeout(DOWNLOAD_TIMEOUT_S):
                sums = await self._get(release.sums_url, 64 * 1024)
                package = await self._get(release.package_url, MAX_BYTES)
        except _TooLarge:
            return "too_large"
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, _Refused) as e:
            logger.warning("plugin: descarga fallida (%s)", describe_error(e))
            return "download_failed"
        expected = expected_sha256(sums, name)
        if expected is None or hashlib.sha256(package).hexdigest() != expected:
            return "checksum_mismatch"  # nada toca el disco sin comprobar
        flags = [ACCEPT_FLAG] if accept and expected == self._shown else []
        folder = Path(tempfile.mkdtemp(prefix="fogar-plugin-"))
        try:
            path = folder / name
            path.write_bytes(package)
            try:
                code, output = await self._run(
                    [*argv, "plugins", "install", f"npm-pack:{path}", "--force", *flags],
                    INSTALL_TIMEOUT_S,
                )
            except OSError as e:
                logger.warning("plugin: no se pudo lanzar OpenClaw (%s)", describe_error(e))
                return "install_failed"
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        if code is None:
            return "install_timeout"
        if code != 0 and not flags and CONSENT_MARK in output:
            surface = await asyncio.to_thread(package_surface, package, self._tools())
            if surface is not None and self._job is not None:
                self._shown = expected
                self._job = {**self._job, "consent": surface}
                return "consent_required"
        if code != 0:
            logger.warning("plugin: `openclaw plugins install` salió con %d", code)
            return "install_failed"
        for attempt in range(HELLO_TRIES):
            if attempt:
                await self._sleep(HELLO_RETRY_S)
            if await self._hello() == release.version:
                return None
        return "not_applied"

    async def aclose(self) -> None:
        async with Teardown("plugin: instalación") as td:
            await td.cancel(self._task, "instalación en curso")
