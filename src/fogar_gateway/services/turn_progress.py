"""Progreso de un turno para el cliente: el mensaje `turn_progress` (#254).

Mientras OpenClaw prepara la respuesta o usa herramientas, el cliente no recibe nada (con
2026.10.5 el texto llega entero en `final`, #241). Este módulo traduce lo que OpenClaw ya cuenta
a un vocabulario corto y estable que es del gateway, no de OpenClaw:

- `preparing`: OpenClaw prepara la ejecución (las fases de arranque de `chat` `state:"status"`).
- `thinking`: el modelo trabaja (`starting_model`, o vuelve a él tras una herramienta).
- `tool`: el agente usa una herramienta; solo su **nombre** (nunca argumentos ni resultado, que
  pueden llevar datos del usuario), y solo si es un identificador (`safe_tool_name`).

Por turno (`TurnProgress`): no se repite un estado igual al último enviado y sale como mucho
uno cada `PROGRESS_MIN_INTERVAL_S`; lo que llega antes se aplaza y sale solo el más reciente.
El envío, siempre entre `turn_start` y `turn_end`, es de `services/turns.py`.
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from fogar_gateway.services.openclaw.models import ToolCallEvent

logger = logging.getLogger(__name__)

ProgressPhase = Literal["preparing", "thinking", "tool"]

# Como mucho un `turn_progress` por turno cada tanto (OpenClaw puede encadenar herramientas).
PROGRESS_MIN_INTERVAL_S = 0.25

# Fases de `chat` `state:"status"` de OpenClaw 2026.10.5 (`ChatRunStartupPhaseSchema`;
# `retrying` llega como `starting_model` con `retry`) → las del gateway. Una fase que no está
# aquí es una fase de arranque nueva (el esquema solo admite fases de arranque): `preparing`.
_OPENCLAW_STATUS: dict[str, ProgressPhase] = {
    "waiting_for_state": "preparing",
    "preparing_workspace": "preparing",
    "naming_worktree": "preparing",
    "creating_worktree": "preparing",
    "running_setup": "preparing",
    "provisioning_environment": "preparing",
    "preparing_context": "preparing",
    "memory_flushing": "preparing",
    "starting_model": "thinking",
}
_UNKNOWN_STATUS: ProgressPhase = "preparing"

# Un nombre de herramienta es un identificador: los de los proveedores de modelos caben en
# `[A-Za-z0-9_-]{1,128}`; se admiten además `.` y `:`. Cualquier otra cosa no sale.
_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_PHASE_RE = re.compile(r"[a-z0-9_]{1,64}")


def safe_tool_name(name: object) -> str | None:
    """El nombre tal cual si es un identificador acotado; si no, None (sin nombre)."""
    return name if isinstance(name, str) and _TOOL_NAME_RE.fullmatch(name) else None


def chat_status_phase(payload: dict) -> ProgressPhase | None:
    """La fase del gateway de un `chat` `state:"status"` de OpenClaw; None si no es uno."""
    if payload.get("state") != "status":
        return None
    phase = payload.get("phase")
    mapped = _OPENCLAW_STATUS.get(phase) if isinstance(phase, str) else None
    if mapped is None:
        shown = phase if isinstance(phase, str) and _PHASE_RE.fullmatch(phase) else "<invalid>"
        logger.debug("OpenClaw chat status phase %s unknown: sent as %s", shown, _UNKNOWN_STATUS)
        return _UNKNOWN_STATUS
    return mapped


def _call_id(value: object) -> str | int | None:
    """El `toolCallId` como clave: solo texto o entero (un objeto o una lista de OpenClaw no
    sirven de clave y romperían el turno); cualquier otra cosa es «sin id»."""
    if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    return None


@dataclass(frozen=True)
class Progress:
    phase: ProgressPhase
    tool: str | None = None  # solo con `tool`; None si el nombre no es seguro

    def message(self, turn_id: str) -> dict:
        return {"type": "turn_progress", "turn_id": turn_id, "phase": self.phase, "tool": self.tool}


class TurnProgress:
    """El progreso de un turno: qué ve el cliente ahora, sin repetir y sin inundar. Sin E/S.

    `offer` devuelve el `Progress` que hay que enviar ya, los segundos que faltan para poder
    enviar (el que llame espera y llama a `flush`) o None (nada que enviar: igual al último).
    """

    def __init__(
        self,
        min_interval: float | None = None,  # None: PROGRESS_MIN_INTERVAL_S al crearlo
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._min = PROGRESS_MIN_INTERVAL_S if min_interval is None else min_interval
        self._clock = clock
        self._open_tools: dict[str | int, str | None] = {}  # toolCallId → nombre, por inicio
        self._latest: Progress | None = None
        self._sent: Progress | None = None
        self._sent_at: float | None = None

    def tool(self, tool_call: ToolCallEvent) -> Progress:
        """El estado tras un evento de herramienta: la que empieza o, al terminar una, la última
        que sigue abierta (herramientas en paralelo); si no queda ninguna, `thinking`."""
        call_id = _call_id(tool_call.tool_call_id)
        if tool_call.phase == "start":
            name = safe_tool_name(tool_call.name)
            if call_id is not None:  # sin id no se puede emparejar con su result
                self._open_tools.pop(call_id, None)
                self._open_tools[call_id] = name
            return Progress("tool", name)
        if call_id is not None:
            self._open_tools.pop(call_id, None)
        if self._open_tools:
            return Progress("tool", next(reversed(self._open_tools.values())))
        return Progress("thinking")

    def text_arrived(self) -> None:
        """Salió texto del turno: para el cliente el progreso ya es viejo. Lo aplazado no sale
        (nunca un progreso viejo detrás de un `token`) y el siguiente estado sale aunque repita
        el último enviado (el cliente lo borró con el `token`)."""
        self._latest = None
        self._sent = None

    def offer(self, progress: Progress) -> Progress | float | None:
        self._latest = progress
        return self.flush()

    def flush(self) -> Progress | float | None:
        """Lo pendiente (el estado más reciente), con las mismas reglas que `offer`."""
        latest = self._latest
        if latest is None or latest == self._sent:
            return None
        now = self._clock()
        if self._sent_at is not None:
            wait = self._sent_at + self._min - now
            if wait > 0:
                return wait
        self._sent, self._sent_at = latest, now
        return latest


# ── Pasos del turno: el mensaje `turn_step` (5.9) ───────────────────────────

StepState = Literal["running", "done", "failed"]
MAX_STEPS = 200  # por turno; los que pasen no se cuentan (client-protocol §5)


# Lo que un paso enseña de su herramienta (5.10, decisión de Sito del 10 dic: como Claude Code). Va a
# quien ve la conversación, como el texto de la respuesta; nunca a un log ni a `gateway_stats`.
DETAIL_MAX = 200  # la línea corta: el comando, la búsqueda, la ruta…
INPUT_MAX = 4000
OUTPUT_MAX = 8000
# Los argumentos que dicen qué hace una herramienta, por orden de preferencia.
_DETAIL_KEYS = (
    "command", "cmd", "query", "q", "url", "path", "file_path", "filePath", "file",
    "pattern", "entity_id", "name", "title", "prompt", "text",
)


def clip(text: str, limit: int) -> str:
    """`text` recortado a `limit` caracteres, con «…» si se cortó."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def step_detail(args: object) -> str | None:
    """Una línea que dice qué hace la llamada (el comando, la búsqueda, la ruta…); None sin nada."""
    if not isinstance(args, dict):
        return None
    keys = [k for k in _DETAIL_KEYS if k in args] + [k for k in args if k not in _DETAIL_KEYS]
    for key in keys:
        value = args[key]
        if isinstance(value, str) and value.strip():
            return clip(" ".join(value.split()), DETAIL_MAX)
    return None


def step_input(args: object) -> str | None:
    """La entrada de la llamada: el comando tal cual si es solo eso, si no sus argumentos en JSON."""
    if isinstance(args, str):
        return clip(args, INPUT_MAX) if args.strip() else None
    if not isinstance(args, dict) or not args:
        return None
    command = args.get("command")
    if isinstance(command, str) and set(args) <= {"command", "workdir", "cwd", "timeout"}:
        return clip(command, INPUT_MAX)
    try:
        text = json.dumps(args, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):  # p. ej. una referencia circular: sin entrada
        return None
    return clip(text, INPUT_MAX)


def step_output(result: object) -> str | None:
    """La salida de la llamada (su texto), recortada."""
    return clip(result, OUTPUT_MAX) if isinstance(result, str) and result.strip() else None


@dataclass(frozen=True)
class Step:
    """Un paso (una herramienta) de un turno: número, nombre seguro, estado, duración y lo que
    se ve de la llamada (`detail`, `input`, `output`, recortados)."""

    n: int
    name: str | None  # `safe_tool_name`: None = sin nombre válido
    state: StepState
    ms: int | None = None  # solo al terminar
    detail: str | None = None
    input: str | None = None
    output: str | None = None  # solo al terminar

    def message(self, turn_id: str) -> dict:
        return {
            "type": "turn_step", "turn_id": turn_id, "step": self.n,
            "name": self.name, "state": self.state, "ms": self.ms,
            "detail": self.detail, "input": self.input, "output": self.output,
        }


class TurnSteps:
    """Los pasos de un turno del canal, compartidos por todos sus suscriptores (misma duración
    para todos, y quien se une a mitad recibe los que lleva). Sin E/S."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._steps: list[Step] = []
        self._open: dict[str | int, tuple[int, float]] = {}  # toolCallId → (número, inicio)

    def apply(self, tool_call: ToolCallEvent) -> Step | None:
        """El paso que cambia con este evento de herramienta, o None (repetido, sin pareja o
        pasado el tope)."""
        call_id = _call_id(tool_call.tool_call_id)
        if tool_call.phase == "start":
            if len(self._steps) >= MAX_STEPS or (call_id is not None and call_id in self._open):
                return None
            step = Step(
                len(self._steps) + 1, safe_tool_name(tool_call.name), "running",
                detail=step_detail(tool_call.args), input=step_input(tool_call.args),
            )
            self._steps.append(step)
            if call_id is not None:  # sin id no se puede emparejar con su result
                self._open[call_id] = (step.n, self._clock())
            return step
        opened = self._open.pop(call_id, None) if call_id is not None else None
        if opened is None:
            return None
        n, started = opened
        state: StepState = "failed" if tool_call.is_error else "done"
        step = replace(
            self._steps[n - 1], state=state, ms=round((self._clock() - started) * 1000),
            output=step_output(tool_call.result),
        )
        self._steps[n - 1] = step
        return step

    def snapshot(self) -> list[Step]:
        return list(self._steps)
