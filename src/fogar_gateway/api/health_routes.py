"""
health_routes.py
~~~~~~~~~~~~~~~~
GET /healthz  — liveness: always 200 if the process is running
GET /ready    — readiness: pings OpenClaw (critical), TTS and transcriber (non-critical)

OpenClaw down → 503 "unavailable"
TTS or transcriber down → 200 "degraded"
All ok → 200 "ok"

A provider set to `off` (voice disabled on purpose) still reports "unavailable" in `services`
but does not count for the aggregate `status`: otherwise a monitor that tolerates a permanent
"degraded" would miss a real outage of the other provider.
"""

import asyncio
import logging
import time

from fastapi import APIRouter, FastAPI, Request, Response

from fogar_gateway.api.deps import PUBLIC
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[PUBLIC])

# /ready is public: without a cache every GET probes the transcriber, the speaker and OpenClaw (#338).
READY_TTL_S = 3.0


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


async def _ping_orchestrator(app: FastAPI) -> str:
    try:
        ok = await app.state.openclaw.ping()
        return "ok" if ok else "unavailable"
    except Exception as e:  # noqa: BLE001 — sonda de salud: cualquier fallo es «unavailable»
        logger.debug("/ready: ping del orquestador falló (%s)", describe_error(e))
        return "unavailable"


async def _ping_transcriber(app: FastAPI) -> str:
    ok = await app.state.speech.stt.probe()
    return "ok" if ok else "unavailable"


async def _ping_tts(app: FastAPI) -> str:
    ok = await app.state.speech.tts.probe()
    return "ok" if ok else "unavailable"


async def _probe(app: FastAPI) -> tuple[int, dict]:
    """One round of probes: (HTTP status, body)."""
    results = await asyncio.gather(
        _ping_orchestrator(app),
        _ping_transcriber(app),
        _ping_tts(app),
        return_exceptions=True,
    )

    def _resolve(name: str, r) -> str:
        if isinstance(r, BaseException):
            logger.debug("/ready: sonda de %s falló (%s)", name, describe_error(r))
            return "unavailable"
        return r

    services = {
        "orchestrator": _resolve("orchestrator", results[0]),
        "transcriber": _resolve("transcriber", results[1]),
        "tts": _resolve("tts", results[2]),
    }

    speech = app.state.speech
    off = {k for k, p in (("transcriber", speech.stt), ("tts", speech.tts)) if p.name == "off"}
    code = 200
    if services["orchestrator"] == "unavailable":
        status = "unavailable"
        code = 503
    elif any(v == "unavailable" for k, v in services.items() if k not in off):
        status = "degraded"
    else:
        status = "ok"
    return code, {"status": status, "services": services}


@router.get("/ready")
async def ready(request: Request, response: Response) -> dict:
    state = request.app.state
    cached = getattr(state, "ready_cache", None)
    # Single flight: concurrent GETs share the running probe, and its result is reused for
    # READY_TTL_S. Keyed on `speech`, which every lifespan builds anew: a cache never outlives its
    # app run.
    if (
        cached is None
        or cached[0] is not state.speech
        or (cached[1].done() and time.monotonic() - cached[2] >= READY_TTL_S)
    ):
        task = asyncio.create_task(_probe(request.app))
        cached = state.ready_cache = (state.speech, task, time.monotonic())
    # shield: a client that hangs up must not cancel the probe the others are waiting for.
    response.status_code, body = await asyncio.shield(cached[1])
    return body
