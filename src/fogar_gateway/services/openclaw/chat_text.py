"""Reconstrucción del texto de una respuesta a partir de eventos `chat` (issues #241, #243).

OpenClaw 2026.10.5 deja de enviar `deltaText` en el `chat` `state:"final"`: el texto
completo viaja solo en `message`. Los tokens ya entregados no se pueden retractar, así
que en cada actualización se emite únicamente la parte que falta.
"""

import logging
import re

from fogar_gateway.services.openclaw.delivery import DELIVERY_HINT, split_delivery

logger = logging.getLogger(__name__)


def extract_message_text(message: object) -> str:
    """Texto de `message` (`{"role","content":[{"type":"text","text":...}]}`).

    Tolera `content` como string y descarta las partes que no son `text`. Cualquier
    forma inesperada devuelve "" en vez de lanzar.
    """
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for part in content:
        if isinstance(part, str):
            continue
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


_RETRACTED_MSG = "text retracted to a prefix of what was already emitted; nothing to emit"
_DIVERGED_MSG = "final text diverges from streamed text; emitting the full final"
_MULTI_FINAL_MSG = "final text does not match a multi-message reply; nothing re-emitted"
# Entre dos mensajes de asistente del mismo run (steer, herramientas): el mismo que pone
# OpenClaw en el `final` que los junta.
MESSAGE_SEPARATOR = "\n\n"


def _is_retraction(emitted: str, text: str) -> bool:
    """`text` es un prefijo estricto y no vacio de lo ya emitido."""
    return bool(text) and len(text) < len(emitted) and emitted.startswith(text)


def _tail(emitted: str, text: str) -> tuple[str, str] | None:
    """(tipo, cola) si `text` encaja con `emitted`; None si diverge. Sin logs.

    tipo: "ok" (sufijo, tambien tras lstrip) o "retract" (prefijo estricto, cola "").
    """
    if text.startswith(emitted):
        return "ok", text[len(emitted):]
    e, f = emitted.lstrip(), text.lstrip()
    if e.strip() and f.startswith(e):
        return "ok", f[len(e):]
    if _is_retraction(emitted, text):
        return "retract", ""
    return None


def missing_tail(emitted: str, final_text: str) -> str:
    """Parte de `final_text` que aún no se emitió.

    1. `final_text` empieza por lo emitido -> el sufijo.
    2. Igual tras quitar espacios iniciales de ambos -> el sufijo del texto sin ellos.
    3. `final_text` es un prefijo estricto y no vacio de lo emitido (retractacion) ->
       nada (lo enviado no se retira) y un log fijo sin contenido.
    4. Lo emitido es solo espacios -> el texto completo, sin WARNING.
    5. Diverge de verdad -> el texto final completo (perder la respuesta es peor que
       repetir un fragmento) y un WARNING fijo, sin contenido.
    """
    hit = _tail(emitted, final_text)
    if hit is not None:
        if hit[0] == "retract":
            logger.info(_RETRACTED_MSG)
        return hit[1]
    if final_text and emitted.strip():
        logger.warning(_DIVERGED_MSG)
    return final_text


_SURROGATE = re.compile("[\ud800-\udfff]")


def _paired(text: str) -> str:
    """Junta las mitades de surrogate que forman pareja y quita las sueltas (B-r4-1): un emoji
    partido entre dos deltas solo se completa al llegar su segunda mitad; mientras, un surrogate
    alto al final no se emite (sigue en `current`, pendiente de su pareja)."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "ignore")


class ChatTextTracker:
    """Aplica la semantica oficial de OpenClaw 2026.10.5 a los eventos `chat` (#243).

    Mantiene `current` (el texto del mensaje segun OpenClaw), `emitted` (lo entregado,
    alineado con `current` tras cada emision) y `all_out` (concatenacion de TODOS los
    tokens entregados en la respuesta). Entrega solo lo que falta, comparando primero
    con `emitted` y, si diverge, con `all_out` (p. ej. tras un reemplazo vacio seguido
    de un `final` con el texto completo).

    - `deltaText` = lo anadido; con `replace:true` es el texto ENTERO de reemplazo.
    - `message` (snapshot) es autoritativo y ya incluye `deltaText`: no se suma dos veces.
    - `final` -> `current` = texto del `message` final.
    - Un `current` vacio (reemplazo/snapshot vacio) no emite ni retracta lo emitido.
    - `aborted`/`error` no emiten cola de texto (decision deliberada).
    - Un run puede traer varios mensajes de asistente (steer, herramientas): un snapshot sin
      `replace` que no casa con nada, o `new_message()` (el canal absorbió un mensaje en este
      run), abre uno nuevo: se emite `MESSAGE_SEPARATOR` y solo su texto. Con varios mensajes,
      un `final` que no casa no se reemite (nunca se repite texto, tampoco por voz).
    - Lo que se compara y se emite va sin las líneas con las que el agente entrega un archivo
      (`delivery.py`); `current` las guarda, porque llegan partidas entre deltas. Una última línea que aún
      podría ser una espera a que se sepa.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.emitted = ""
        self.current = ""
        self.all_out = ""
        self._surrogates = False  # `current` trae alguna mitad de surrogate
        self._new_message = False  # el próximo texto empieza otro mensaje del run
        self._multi = False  # el run ya tuvo más de un mensaje de asistente
        self._delivers = False  # `current` puede traer una línea que entrega un archivo
        self._held = ""  # lo que esperaba del mensaje anterior al empezar otro

    def new_message(self) -> None:
        """Lo que llegue ahora es otro mensaje de asistente del mismo run (steer: el canal
        absorbió un mensaje en este run). Sin nada emitido aún no cambia nada."""
        hit = _tail(self.emitted, self._shown(partial=False))
        held = hit[1] if hit is not None else ""
        if self.all_out or held:
            self._held = self._held or held
            self.emitted = ""
            self.current = ""
            self._surrogates = self._delivers = False
            self._new_message = True
            self._multi = True

    @property
    def multi(self) -> bool:
        """El run ya tuvo más de un mensaje de asistente."""
        return self._multi

    def complete(self, text: str) -> str:
        """El texto entero del primer mensaje del run (su `session.message` de asistente): la
        cola que le falta a lo emitido, o "". Con `steer`, OpenClaw deja de mandar los deltas de
        ese mensaje al absorber otro, y su `session.message` llega antes que la marca del
        absorbido: así el mensaje sale entero antes que el siguiente. Solo si extiende lo
        emitido y aún no empezó otro mensaje; si no, nada (copia de lo ya enviado, o tarde)."""
        if self._multi or not self.emitted:
            return ""
        shown, _ = split_delivery(_paired(text))
        hit = _tail(self.emitted, shown)
        if hit is None or hit[0] != "ok" or not hit[1]:
            return ""
        self._set(text)
        self.emitted = shown
        self.all_out += hit[1]
        return hit[1]

    def _set(self, text: str, append: bool = False) -> None:
        """Change `current`, scanning for surrogate halves only the part that is new: a delta, or
        the end of a snapshot that starts with `current` (#376). Each frame is still O(n) (the
        prefix comparison and the join), just much cheaper than a regex over the whole text."""
        if append:
            scan, extends = text, True
        elif text.startswith(self.current):
            scan, extends = text[len(self.current):], True
        else:
            scan, extends = text, False
        self._surrogates = (extends and self._surrogates) or bool(_SURROGATE.search(scan))
        # Desde el principio de la línea a medias: el trozo que la completa puede no decir nada solo.
        line = self.current.rfind("\n") + 1 if extends else 0
        self._delivers = (extends and self._delivers) or bool(
            DELIVERY_HINT.search(self.current[line:] + scan if extends else scan)
        )
        self.current = self.current + text if append else text

    def _shown(self, partial: bool) -> str:
        """`current` ya limpio (sin surrogates sueltos, B-r4-1, ni líneas que entregan archivos): lo que
        se compara y se emite. `partial`: puede llegar más."""
        text = _paired(self.current) if self._surrogates else self.current
        if self._delivers:
            return split_delivery(text, partial=partial)[0]
        if not partial:
            return text
        line = text.rfind("\n") + 1
        return text[:line] + split_delivery(text[line:], partial=True)[0]

    def _emit_missing(self, final: bool = False) -> str:
        current = self._shown(partial=not final)
        if not current and not (final and self._held):
            return ""
        if self._new_message:
            held, self._held = self._held, ""
            hit = _tail(self.all_out + held, current) if current else None
            if final and (hit is None or hit[0] != "ok"):
                logger.info(_MULTI_FINAL_MSG)
                self.all_out += held
                return held
            self._new_message = False
            # El texto del mensaje nuevo, separado del anterior; o un snapshot acumulado, que lo sigue.
            out = held + (hit[1] if hit is not None and hit[0] == "ok" else MESSAGE_SEPARATOR + current)
            self.emitted = current
            self.all_out += out
            return out
        hit = _tail(self.emitted, current) or _tail(self.all_out, current)
        if hit is None and self._multi:
            logger.info(_MULTI_FINAL_MSG)
            return ""
        if hit is None:
            if self.all_out.strip():
                logger.warning(_DIVERGED_MSG)
            out = current
        elif hit[0] == "retract":
            # Lo enviado no se puede retirar: se conserva `emitted` para no duplicar
            # si el texto vuelve a crecer.
            logger.info(_RETRACTED_MSG)
            return ""
        else:
            out = hit[1]
        self.emitted = current
        self.all_out += out
        return out

    def _starts_message(self, snapshot: str) -> bool:
        """Un snapshot sin `replace` que no sigue ni a lo emitido ni a todo lo dicho: otro
        mensaje de asistente del run (OpenClaw manda `replace:true` en toda reescritura)."""
        if self.current and snapshot.startswith(self.current):
            return False  # lo de siempre: el mismo mensaje, que crece
        text, _ = split_delivery(_paired(snapshot), partial=True)
        return bool(text) and bool(self.all_out) and not self._new_message and (
            _tail(self.emitted, text) is None and _tail(self.all_out, text) is None
        )

    def feed(self, payload: dict) -> str:
        """Texto a emitir como token para este evento `chat` ("" si nada)."""
        state = payload.get("state")
        delta = payload.get("deltaText")
        if not isinstance(delta, str):
            delta = None
        message = payload.get("message")
        has_snapshot = isinstance(message, dict)
        snapshot = extract_message_text(message) if has_snapshot else ""

        if state == "final":
            if has_snapshot and (snapshot or delta is None):
                self._set(snapshot)
            elif delta:
                self._set(delta, append=True)
            out = self._emit_missing(final=True)
            self.reset()
            return out

        if state not in (None, "delta"):
            # Otros estados (status, aborted, error...) solo conservan el comportamiento
            # legacy de deltaText: nunca emiten cola a partir de `message`.
            if not delta:
                return ""
            self._set(delta, append=True)
            return self._emit_missing()

        if has_snapshot:
            if payload.get("replace") is not True and self._starts_message(snapshot):
                self.new_message()
            self._set(snapshot)  # autoritativo: ya incluye deltaText
        elif delta is not None and payload.get("replace") is True:
            self._set(delta)
        elif delta:
            self._set(delta, append=True)
        else:
            return ""
        return self._emit_missing()
