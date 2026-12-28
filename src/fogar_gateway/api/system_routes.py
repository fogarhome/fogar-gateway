"""
system_routes.py
~~~~~~~~~~~~~~~~
El sistema (5.0, #411; antes en `/admin`): estado en vivo, sesiones, servicios, voz y vías de
acceso. Leer exige `home:read`; reconectar OpenClaw, `home:admin`.

  GET    /system/state               — instantánea viva (gateway con `dashboards`, servicios con el
                                       acceso a OpenClaw: permisos, token y emparejamiento; totales,
                                       sesiones)
  GET    /system/state/stream        — la misma instantánea por SSE cada STATE_STREAM_INTERVAL_S
  GET    /system/sessions[/{id}]     — sesiones en memoria
  GET    /system/services/orchestrator | transcriber | tts — estado de cada servicio
  POST   /system/services/orchestrator/reconnect (202)
  GET    /system/orchestrator/agents  — dónde ejecuta comandos y abre archivos cada agente
  GET    /system/orchestrator/plugin  — el plugin Fogar: instalada, publicadas, si se puede instalar
  POST   /system/orchestrator/plugin/check — lo mismo consultando GitHub ya (1/min)
  POST   /system/orchestrator/plugin/install (202) — instala una versión oficial en segundo plano
  GET    /system/speech              — proveedores de voz
  GET    /system/access              — vías para llegar al gateway, verificadas (caché 15 s)
"""

import asyncio
import json
import logging
import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlmodel import Session
from starlette.background import BackgroundTask

from fogar_gateway._version import __version__
from fogar_gateway.api.deps import confirmation_required, current_actor, gate, require_scope, sees
from fogar_gateway.core.streaming import ClosingStreamingResponse
from fogar_gateway.db.database import get_engine
from fogar_gateway.services.audit import audit_required, foreign_conversations
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.authz.registry import SYSTEM_ACCESS_READ, SYSTEM_SESSIONS_READ
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.execution import execution
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.openclaw.models import OrchestratorAccess, access_texts
from fogar_gateway.services.plugin_updates import PluginUpdateError
from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus
from fogar_gateway.services.scopes import (
    HOME_READ,
)
from fogar_gateway.services.stats import gateway_stats

STATE_STREAM_INTERVAL_S = 1.0
# Vida máxima de cada stream: por debajo del --timeout-graceful-shutdown (35 s) de la
# imagen, para que un panel abierto no bloquee el apagado; el panel reconecta.
STATE_STREAM_MAX_S = 25.0
# Flujos /system/state/stream abiertos ahora: el dashboard abre uno al entrar en Estado, y
# `fogar-gw onboard` lo usa para confirmar que te has conectado. La CLI nunca abre ninguno.
_open_streams = 0

logger = logging.getLogger(__name__)

# Leer es `home:read`; reconectar OpenClaw, `home:admin` (5.0, #411).
router = APIRouter(prefix="/system", dependencies=[Depends(require_scope(HOME_READ))])
_STATE_READ = gate("system.state.read")
_SERVICES_READ = gate("system.services.read")


# ---------------------------------------------------------------------------
# Sessions — observabilidad en memoria
# ---------------------------------------------------------------------------


def _serialize_events(events) -> list[dict]:
    return [
        {
            "stage": e.stage,
            "ts_ms": round(e.ts_ms),
            "elapsed_ms": round(e.elapsed_ms),
            "turn": e.turn,  # la web agrupa las etapas por turno (M18)
            "meta": e.meta,
        }
        for e in events
    ]


def _session_summary(record) -> dict:
    t = record.tracker
    return {
        "session_id": record.session_id,
        "client_id": record.client_id,
        "status": record.status,
        "input_mode": record.input_mode,
        "output_mode": record.output_mode,
        "started_at": record.started_at.isoformat(),
        "ended_at": record.ended_at.isoformat() if record.ended_at else None,
        "turn_count": t.turn_count,
        "last_latencies": {
            "llm_first_token_ms": t.llm_first_token_ms(),
            "tts_first_chunk_ms": t.tts_first_chunk_ms(),
            "turn_e2e_ms": t.turn_e2e_ms(),
        },
    }


def _session_detail(record) -> dict:
    t = record.tracker
    events = t.events

    end_event = next((e for e in reversed(events) if e.stage == "session_end"), None)
    duration_s = end_event.meta.get("duration_s") if end_event else None

    by_turn: dict[int, dict] = defaultdict(dict)
    for e in events:
        by_turn[e.turn][e.stage] = e

    llm_latencies = [
        round(turn_events["llm_first_token"].ts_ms - turn_events["llm_start"].ts_ms, 1)
        for turn_events in by_turn.values()
        if "llm_start" in turn_events and "llm_first_token" in turn_events
    ]
    avg_llm_first_token_ms = (
        round(sum(llm_latencies) / len(llm_latencies), 1) if llm_latencies else None
    )

    e2e_latencies = list(t.turn_e2e_latencies().values())
    avg_turn_e2e_ms = round(sum(e2e_latencies) / len(e2e_latencies), 1) if e2e_latencies else None

    return {
        **_session_summary(record),
        "summary": {
            "turn_count": t.turn_count,
            "duration_s": duration_s,
            "avg_llm_first_token_ms": avg_llm_first_token_ms,
            "avg_turn_e2e_ms": avg_turn_e2e_ms,
        },
        "events": _serialize_events(events),
    }


# Las sesiones de todos los aparatos (quién habla y cuándo, también de las personas): lectura
# sensible, solo admin/owner.
@router.get("/sessions", dependencies=[gate(SYSTEM_SESSIONS_READ)])
async def list_sessions(request: Request) -> dict:
    registry = request.app.state.session_registry
    sessions = registry.get_all()
    active = sum(1 for s in sessions if s.status == "active")
    return {
        "active": active,
        "total": len(sessions),
        "sessions": [_session_summary(s) for s in sessions],
    }


@router.get("/sessions/{session_id}", dependencies=[gate(SYSTEM_SESSIONS_READ)])
async def get_session(session_id: str, request: Request) -> dict:
    registry = request.app.state.session_registry
    record = registry.get(session_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return _session_detail(record)


# ---------------------------------------------------------------------------
# Orchestrators — estado y control
# ---------------------------------------------------------------------------


@router.get("/services/orchestrator", dependencies=[_SERVICES_READ])
async def get_orchestrator_status(request: Request) -> dict:
    s = request.app.state.openclaw.status()
    return {
        "name": s.name,
        "state": s.state.value,
        "connected_at": s.connected_at.isoformat() if s.connected_at else None,
        "reconnect_attempts": s.reconnect_attempts,
        "last_error": s.last_error,
    }


@router.post("/services/orchestrator/reconnect", status_code=202)
async def post_orchestrator_reconnect(
    request: Request,
    decision: Decision = gate("system.orchestrator.reconnect"),
    actor: Actor = Depends(current_actor),
) -> dict:
    """Retry now: cuts the reconnect loop's wait short (#272). Does not block on the handshake.

    `{"accepted": false}` when nothing was done: OpenClaw is already CONNECTED (reconnecting
    would tear down a healthy socket and fail in-flight turns) or the gateway is shutting down.
    Un `manage`: sin fila en la auditoría no se hace (503 `audit_unavailable`); si no hay nada que
    hacer (ya conectado) no cambia nada y no deja fila."""
    openclaw = request.app.state.openclaw
    if openclaw.status().state == ConnectionState.CONNECTED:
        return {"accepted": False}
    await audit_required(actor, decision, resource_type="orchestrator")
    return {"accepted": openclaw.trigger_reconnect()}


@router.get("/orchestrator/agents", dependencies=[_SERVICES_READ])
async def get_agents_execution(request: Request) -> dict:
    """Dónde ejecuta comandos y abre archivos cada agente, según la configuración de OpenClaw. De
    ella solo sale esto."""
    openclaw = request.app.state.openclaw
    try:
        config = (await openclaw.request("config.get", {})).get("config")
        info = openclaw.gateway_info
        return {"agents": execution(config, info.agents if info is not None else ())}
    except OrchestratorRequestError as e:
        code = str(e)  # estable
        raise HTTPException(502 if code == ORCHESTRATOR_ERROR else 503, code) from None
    except ValueError:
        raise HTTPException(502, ORCHESTRATOR_ERROR) from None


class IsolationSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: StrictBool = False


def _isolation_error(e: OrchestratorRequestError) -> HTTPException:
    code = str(e)  # estable
    return HTTPException(502 if code == ORCHESTRATOR_ERROR else 503, code)


@router.get("/orchestrator/isolation", dependencies=[gate("system.orchestrator.isolation.read")])
async def get_isolation(request: Request) -> dict:
    """Los tres ajustes de todo OpenClaw que separan a los agentes entre sí: el de ahora (`null` = sin
    poner) y el que Fogar propone, y si lo guardado ya está aplicado. No cambia nada."""
    try:
        return _home_seen(request, await request.app.state.agent_setup.isolation())
    except OrchestratorRequestError as e:
        raise _isolation_error(e) from None


@router.post("/orchestrator/isolation")
async def set_isolation(
    body: IsolationSet,
    request: Request,
    decision: Decision = gate("system.orchestrator.isolation.set"),
    actor: Actor = Depends(current_actor),
) -> dict:
    """Pone los tres, con `confirm: true` y apuntado ANTES (sin fila no se cambia nada)."""
    if not body.confirm:
        raise confirmation_required()
    await audit_required(actor, decision, resource_type="orchestrator_isolation")
    try:
        return _home_seen(request, await request.app.state.agent_setup.isolate())
    except OrchestratorRequestError as e:
        raise _isolation_error(e) from None


def _home_seen(request: Request, result: dict) -> dict:
    """Lo recién leído vale ya para la conversación del hogar: el turno siguiente no espera. `home` pasa a
    ser lo que vale (lo guardado y aún sin aplicar no aísla una casa que no lo estaba)."""
    guard, home = getattr(request.app.state, "home_isolation", None), result.get("home")
    if guard is not None and home is not None:
        guard.set(home, applied=result.get("applied", True))
        result["home"] = guard.state
    return result


# ---------------------------------------------------------------------------
# El plugin Fogar de OpenClaw — versiones e instalación (services/plugin_updates.py)
# ---------------------------------------------------------------------------

_PLUGIN_READ = gate("system.orchestrator.plugin.read")
_PLUGIN_ERRORS = {"cannot_install": 503, "install_in_progress": 409, "unknown_version": 422}


class PluginInstall(BaseModel):
    # Solo una versión de la lista oficial: un campo de más (una URL, una ruta) es un 422.
    model_config = ConfigDict(extra="forbid")
    version: str
    confirm: StrictBool = False
    accept_capabilities: StrictBool = False  # las que enseñó un `consent_required`


@router.get("/orchestrator/plugin", dependencies=[_PLUGIN_READ])
async def get_plugin(request: Request) -> dict:
    return await request.app.state.plugin_updates.overview()


@router.post("/orchestrator/plugin/check", dependencies=[_PLUGIN_READ])
async def check_plugin(request: Request) -> dict:
    return await request.app.state.plugin_updates.overview(force=True)


@router.post("/orchestrator/plugin/install", status_code=202)
async def install_plugin(
    body: PluginInstall,
    request: Request,
    decision: Decision = gate("system.orchestrator.plugin.install"),
    actor: Actor = Depends(current_actor),
) -> dict:
    """Instala una versión oficial del plugin: pide `confirm: true` y se audita ANTES de empezar
    (sin fila no se instala: 503 `audit_unavailable`). El trabajo sigue en segundo plano: su
    estado está en `GET /system/orchestrator/plugin` y en `/system/state` (`tools.job`)."""
    if not body.confirm:
        raise confirmation_required()

    async def audit() -> None:
        await audit_required(
            actor, decision, resource_type="orchestrator_plugin",
            target=body.version + (" accept_capabilities" if body.accept_capabilities else ""),
        )

    try:
        job = await request.app.state.plugin_updates.install(
            body.version, audit, accept_capabilities=body.accept_capabilities
        )
    except PluginUpdateError as e:
        raise HTTPException(_PLUGIN_ERRORS[e.code], detail={"code": e.code}) from None
    return {"job": job}


# ---------------------------------------------------------------------------
# Transcriber / TTS — estado (solo lectura; ver docstring del módulo)
# ---------------------------------------------------------------------------


@router.get("/services/transcriber", dependencies=[_SERVICES_READ])
async def get_transcriber_status(request: Request) -> dict:
    """Transcriber has no process-level connection (one instance per audio
    session) — this reports live readiness via the STT provider's probe, wrapped
    in the same shape as the other two status endpoints for consistency."""
    stt = request.app.state.speech.stt
    await stt.probe()
    s = stt.status()
    body = {
        "name": s.name,
        "provider": stt.name,
        "state": s.state.value,
        "connected_at": s.connected_at.isoformat() if s.connected_at else None,
        "reconnect_attempts": s.reconnect_attempts,
        "last_error": s.last_error,
    }
    counters = getattr(stt, "counters", None)  # diagnóstico opcional (ElevenLabs)
    if callable(counters):
        body["counters"] = counters()
    return body


@router.get("/services/tts", dependencies=[_SERVICES_READ])
async def get_tts_status(request: Request) -> dict:
    tts = request.app.state.speech.tts
    s = tts.status()
    body = {
        "name": s.name,
        "provider": tts.name,
        "state": s.state.value,
        "connected_at": s.connected_at.isoformat() if s.connected_at else None,
        "reconnect_attempts": s.reconnect_attempts,
        "last_error": s.last_error,
    }
    counters = getattr(tts, "counters", None)  # diagnóstico opcional (ElevenLabs)
    if callable(counters):
        body["counters"] = counters()
    return body


# ---------------------------------------------------------------------------
# Proveedores de voz — estado (se eligen al arrancar con STT_PROVIDER/TTS_PROVIDER)
# ---------------------------------------------------------------------------


@router.get("/speech", dependencies=[_SERVICES_READ])
async def get_speech(request: Request) -> dict:
    speech = request.app.state.speech
    return {
        "stt": {"provider": speech.stt.name, "state": speech.stt.state.value},
        "tts": {"provider": speech.tts.name, "state": speech.tts.state.value},
        # La puerta solo existe en el STT de ElevenLabs: con fogar es siempre "off".
        "audio_gate": getattr(speech.stt, "audio_gate", "off"),
    }


# ---------------------------------------------------------------------------
# Estado vivo (#219) — barato cada segundo: estado en memoria, sin probe()
# ---------------------------------------------------------------------------


def _service_state(s: ServiceStatus) -> dict[str, Any]:
    return {"state": s.state.value, "last_error": s.last_error}


def _foreign(ids: set[str], viewer: Actor) -> set[str]:
    with Session(get_engine()) as db:
        foreign = foreign_conversations(db, viewer, ids)
    return {cid for cid in ids if foreign(cid)}


async def _mask_foreign(sessions: list[dict[str, Any]], viewer: Actor | None) -> None:
    """La conversación privada de otra persona sale como `conversation: null` + `masked`, como en
    `/home/audit` (`foreign_conversations`); la máquina (`viewer` None o `system`) las ve todas. La
    BD, en un hilo: con el pool lleno, el bucle (y con él todo el gateway) no se queda esperando."""
    ids = {row["conversation"]["id"] for row in sessions if row.get("conversation")}
    hidden: set[str] = set()
    if ids and viewer is not None:
        try:
            hidden = await asyncio.to_thread(_foreign, ids, viewer)
        except Exception as e:  # noqa: BLE001 — sin la BD no se sabe: se ocultan todas
            logger.debug("state masking failed (%s)", type(e).__name__)
            hidden = ids
    for row in sessions:
        conv = row.get("conversation")
        row["masked"] = conv is not None and conv["id"] in hidden
        if row["masked"]:
            row["conversation"] = None


async def _state(app: FastAPI, with_sessions: bool, with_access: bool, viewer: Actor) -> dict[str, Any]:
    """`_build_state` con la conversación privada de otros ya tapada para quien mira."""
    body = _build_state(app, with_sessions, with_access)
    await _mask_foreign(body["sessions"], viewer)
    return body


def _build_state(app: FastAPI, with_sessions: bool = True, with_access: bool = True) -> dict[str, Any]:
    """`with_sessions=False` para quien no puede leer las sesiones (`system.sessions.read`): el
    recuento va en `totals`, pero no quién está conectado ni qué hace. `with_access=False` para
    quien no puede leer el acceso (`system.access.read`): el orquestador solo con `state` y
    `last_error` (sin permisos concedidos, token ni emparejamiento) y sin el bloque `mdns`
    (direcciones de red, lo mismo que `/system/access`). Sin tapar la conversación privada de otros
    (lo que ve la máquina): las rutas pasan por `_state`."""
    speech = app.state.speech
    access = getattr(app.state, "openclaw_access", OrchestratorAccess()).as_dict()
    bridges = app.state.client_registry.bridges()
    sessions: list[dict[str, Any]] = []
    for bridge in bridges if with_sessions else ():
        try:
            row = bridge.snapshot()
            record = app.state.session_registry.get(row["session_id"])
            if record is not None:
                summary = _session_summary(record)
                row["started_at"] = summary["started_at"]
                row["last_latencies"] = summary["last_latencies"]
        except Exception as e:  # noqa: BLE001 — una sesión rota no tumba la instantánea entera
            logger.debug("snapshot de sesión omitido: %s", type(e).__name__)
            continue
        sessions.append(row)
    return {
        "gateway": {
            "started_at": gateway_stats.started_at.isoformat(),
            "uptime_s": round(time.monotonic() - gateway_stats.started_monotonic, 3),
            "version": __version__,
            "dashboards": _open_streams,
        },
        "services": {
            "orchestrator": {
                **_service_state(app.state.openclaw.status()),
                # Permisos concedidos, admin, token en uso y emparejamiento (M19); sin secretos,
                # pero es la postura de seguridad: solo para quien lee el acceso. También si OpenClaw
                # aísla las conversaciones (sin ello no se atiende la del hogar).
                **(
                    {**access, **access_texts(access), "home_isolation": _home_isolation(app)}
                    if with_access else {}
                ),
            },
            "stt": {"provider": speech.stt.name, **_service_state(speech.stt.status())},
            "tts": {"provider": speech.tts.name, **_service_state(speech.tts.status())},
        },
        "totals": {
            **gateway_stats.snapshot(),
            "sessions_active": len(sessions) if with_sessions else len(bridges),
        },
        "sessions": sessions,
        "home_assistant": _home_assistant(app),
        # El anuncio mDNS (#472); un app sin él (tests sin lifespan) no lo manda.
        **(
            {"mdns": app.state.mdns.snapshot()}
            if with_access and hasattr(app.state, "mdns")
            else {}
        ),
        # Las herramientas de los aparatos (#480); sin lifespan, sin bloque.
        **({"tools": _tools(app)} if hasattr(app.state, "tool_link") else {}),
    }


def _home_isolation(app: FastAPI) -> str | None:
    """`isolated`, `not_isolated`, `unknown` o None (aún sin leer; se lee ahora en segundo plano)."""
    guard = getattr(app.state, "home_isolation", None)
    if guard is None:
        return None
    if guard.state is None:
        guard.changed()
    return guard.state


def _tools(app: FastAPI) -> dict[str, Any]:
    """El plugin Fogar (`status`, versión, familias, nombres desconocidos) y cuántos aparatos
    ofrecen herramientas ahora."""
    return {
        **app.state.tool_link.state(),
        "devices": app.state.tool_catalog.device_count(time.monotonic()),
        # La última versión publicada que se conoce y la instalación en curso (sin consultar GitHub).
        **app.state.plugin_updates.summary(),
    }


def _home_assistant(app: FastAPI) -> dict[str, Any]:
    """El puente (#457) y, si está conectado, el túnel de su API (#462)."""
    block = app.state.ha_link.snapshot()
    if block.get("connected"):
        summary = app.state.ha_home.summary()
        block["tunnel"] = {
            "status": summary["status"],
            "synced_at": summary["synced_at"],
            "entities": summary["counts"]["entities"],
        }
    return block


@router.get("/state", dependencies=[_STATE_READ])
async def get_state(
    request: Request,
    with_sessions: bool = Depends(sees(SYSTEM_SESSIONS_READ)),
    with_access: bool = Depends(sees(SYSTEM_ACCESS_READ)),
    actor: Actor = Depends(current_actor),
) -> dict:
    return await _state(request.app, with_sessions, with_access, actor)


# The open streams by device: `close_state_streams` cuts them when its role or scopes change (as
# `/events` and `/home/ha/stream` already do), because `with_sessions`/`with_access` were decided
# when it opened. The machine's (no device) are under None, for `close_all_state_streams`.
_state_cuts: dict[str | None, set[asyncio.Event]] = defaultdict(set)


def close_state_streams(client_id: str) -> None:
    """Corta ya los `/system/state/stream` abiertos de un aparato: al reconectar se rehacen con sus
    permisos de ahora."""
    for cut in _state_cuts.get(client_id, ()):
        cut.set()


def close_all_state_streams() -> None:
    """Ends every open `/system/state/stream` now: the server is stopping (`core/server_exit`)."""
    for cuts in _state_cuts.values():
        for cut in cuts:
            cut.set()


@router.get("/state/stream", dependencies=[_STATE_READ])
async def get_state_stream(
    request: Request,
    with_sessions: bool = Depends(sees(SYSTEM_SESSIONS_READ)),
    with_access: bool = Depends(sees(SYSTEM_ACCESS_READ)),
    actor: Actor = Depends(current_actor),
) -> StreamingResponse:
    # El corte se registra aquí, antes de devolver la respuesta: un generador no arranca hasta que se
    # lee, y un `close_state_streams` entre medias no encontraría nada que cortar (el stream seguiría
    # con los permisos viejos).
    cut = asyncio.Event()
    device_id = actor.device_id  # None: the machine (only the shutdown cuts it)
    _state_cuts[device_id].add(cut)

    def forget() -> None:  # idempotente: lo llaman el generador y, si nunca arrancó, la respuesta
        _state_cuts[device_id].discard(cut)
        if not _state_cuts[device_id]:
            del _state_cuts[device_id]

    async def state_stream():
        global _open_streams
        _open_streams += 1
        try:
            deadline = time.monotonic() + STATE_STREAM_MAX_S
            while not cut.is_set() and time.monotonic() < deadline and not await request.is_disconnected():
                body = await _state(request.app, with_sessions, with_access, actor)
                yield f"data: {json.dumps(body)}\n\n"
                try:  # el corte despierta la espera; sin corte, es el intervalo de siempre
                    await asyncio.wait_for(cut.wait(), STATE_STREAM_INTERVAL_S)
                except TimeoutError:
                    continue
        finally:
            _open_streams -= 1
            forget()

    return ClosingStreamingResponse(
        state_stream(),
        media_type="text/event-stream",
        background=BackgroundTask(forget),
        # D-r6-5: que un proxy (nginx) no retenga los eventos.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


_ACCESS_TTL_S = 15.0
_access_cache: tuple[float, dict] | None = None  # (monotonic, respuesta)


@router.get("/access", dependencies=[gate(SYSTEM_ACCESS_READ)])
async def get_access() -> dict:
    """Vías de acceso verificadas; `collect` abre sockets y subprocesos, va a un hilo."""
    global _access_cache
    from starlette.concurrency import run_in_threadpool

    from fogar_gateway import access
    from fogar_gateway.api.pairing_routes import (
        INSTANCE_ID,  # import tardío: ese módulo importa este
    )
    from fogar_gateway.cli.serve import PORT
    from fogar_gateway.core.config import settings
    from fogar_gateway.services.mdns import uvicorn_listen

    now = time.monotonic()
    if _access_cache and now - _access_cache[0] < _ACCESS_TTL_S:
        return _access_cache[1]
    # El puerto con el que escucha ESTE proceso (`uvicorn --port N`); 8004 solo si no se sabe.
    listen = uvicorn_listen()
    routes = await run_in_threadpool(
        access.collect,
        settings.GATEWAY_HOST,
        listen.port if listen else PORT,
        access.configured_public_urls(),
        INSTANCE_ID,
        listening=True,  # quien responde es este proceso: el gateway escucha
    )
    body = {"docker": access.in_docker(), "routes": [r.as_dict() for r in routes]}
    _access_cache = (now, body)
    return body
