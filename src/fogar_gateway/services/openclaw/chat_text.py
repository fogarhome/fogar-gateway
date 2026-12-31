"""Reconstrucción del texto de una respuesta a partir de eventos `chat` (issues #241, #243).

OpenClaw 2026.10.5 deja de enviar `deltaText` en el `chat` `state:"final"`: el texto
completo viaja solo en `message`. Los tokens ya entregados no se pueden retractar, así
que en cada actualización se emite únicamente la parte que falta.
"""

import logging
import re

from fogar_gateway.services.openclaw.delivery import DeliveryText, split_delivery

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
    parts: list[str] = []
    for part in content:
        text = part.get("text") if isinstance(part, dict) and part.get("type") == "text" else None
        if not isinstance(text, str):
            continue
        if parts and any(split_delivery(line)[1] for line in (parts[-1].rpartition("\n")[2], text.partition("\n")[0])):
            parts.append("\n")  # la línea que entrega un archivo es entera de su bloque
        parts.append(text)
    return "".join(parts)


_RETRACTED_MSG = "text retracted to a prefix of what was already emitted; nothing to emit"
_DIVERGED_MSG = "final text diverges from streamed text; emitting the full final"
_MULTI_FINAL_MSG = "final text does not match a multi-message reply; nothing re-emitted"
# Entre dos mensajes de asistente del mismo run (steer, herramientas): el mismo que pone
# OpenClaw en el `final` que los junta.
MESSAGE_SEPARATOR = "\n\n"


def separator(said: str) -> str:
    """El que va detrás de `said`: si acababa en la línea de un archivo, el salto de antes de ella sigue ahí,
    y en el `final` que los junta es uno de los dos."""
    return "\n" if said.endswith("\n") else MESSAGE_SEPARATOR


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
    - Un `current` vacio (reemplazo/snapshot vacio) no emite ni retracta lo emitido: así cierra OpenClaw un
      mensaje (antes de una herramienta, al acabar), y el `replace:true` que sigue es ya otro. Lo que los
      deltas no trajeron de él lo dice su `session.message` (`saw_whole`).
    - `aborted`/`error` no emiten cola de texto (decision deliberada).
    - Un run puede traer varios mensajes de asistente (steer, herramientas): un snapshot sin
      `replace` que no casa con nada, o `new_message()` (el canal absorbió un mensaje en este
      run), abre uno nuevo: se emite `MESSAGE_SEPARATOR` y solo su texto. Con varios mensajes,
      un `final` que no casa no se reemite (nunca se repite texto, tampoco por voz).
    - Lo que se compara y se emite va sin las líneas con las que el agente entrega un archivo
      (`delivery.py`); `current` las guarda, porque llegan partidas entre deltas. Una última línea que aún
      podría ser una espera a que se sepa. Un snapshot que no sigue a `current` y del que aún no se ve nada
      («M», «**»), o que puede ser un recorte, queda en duda (`_doubt`): es otro mensaje en cuanto lo que
      sigue no casa con lo dicho.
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
        self._clean = DeliveryText()  # `current` sin las líneas que entregan archivos, hasta donde va leído
        self._held = ""  # lo que esperaba de los mensajes anteriores al empezar otro
        self._file_last = False  # el mensaje anterior acababa en la línea de un archivo
        self._doubt: str | None = None  # puede haber empezado otro: lo que esperaba del anterior
        self._emptied = False  # el mensaje acabó: OpenClaw vació el texto o llamó a una herramienta
        self._whole = ""  # el mensaje entero, según su `session.message`

    def new_message(self) -> None:
        """Lo que llegue ahora es otro mensaje de asistente del mismo run (steer: el canal
        absorbió un mensaje en este run). Sin nada emitido aún no cambia nada."""
        if self._doubt is not None and self._is_other():
            self._open_message(self._doubt)  # lo que estaba en duda era otro, y ya acabó
        held = self._unsaid()
        if held and self._new_message:
            held = self._gap(self.all_out + self._held) + held  # de ese mensaje no salió nada: tampoco su separador
        self._note_end()
        if self.all_out or self._held or held:
            self._open_message(held)
            self.current = ""
            self._surrogates = False
            self._clean = DeliveryText()

    def saw_whole(self, text: str) -> None:
        """Un mensaje de asistente entero. No se emite ya, que aún puede llegar un delta suyo: lo que falte
        sale cuando OpenClaw vacíe el texto. Cortado para mostrarlo (8.000 caracteres) no vale: queda para el `final`."""
        self._whole = "" if text.endswith("\n...(truncated)...") else text

    def tool_called(self) -> None:
        """Un `replace` detrás de una herramienta es ya otro mensaje; un delta puede seguir al de antes
        (`claude-cli` los junta)."""
        self._emptied = True

    def _note_end(self) -> None:
        """`current` acaba aquí: si lo último era la línea de un archivo, de ella queda el salto de antes."""
        if shown := self._shown(partial=False):
            self._file_last = shown.endswith("\n") and not self.current.endswith("\n")

    def _gap(self, said: str) -> str:
        return separator(said) if self._file_last else MESSAGE_SEPARATOR

    def _open_message(self, held: str) -> None:
        self._held += held
        self._doubt = None
        self.emitted = ""
        self._new_message = self._multi = True

    def _is_other(self) -> bool:
        """Lo que estaba en duda, si ya no llega más de ello, no es lo dicho antes."""
        return self._doubt is not None and not self._follows(self._shown(partial=False), self._doubt)

    def _follows(self, text: str, held: str) -> bool:
        """`text` sigue (o recorta) lo dicho o, si aún no se dijo nada, lo que esperaba."""
        return any(_tail(said or held, text) is not None for said in (self.emitted, self.all_out))

    def _unsaid(self) -> str:
        """Lo que `current` aún no ha dicho, si ya no fuera a llegar más de él."""
        hit = _tail(self.emitted, self._shown(partial=False))
        return hit[1] if hit is not None else ""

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
        if self._multi or self._doubt is not None or not self.emitted:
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
        if not extends:
            self._clean = DeliveryText()
        self.current = self.current + text if append else text

    def _shown(self, partial: bool) -> str:
        """`current` ya limpio (sin surrogates sueltos, B-r4-1, ni líneas que entregan archivos): lo que
        se compara y se emite. `partial`: puede llegar más. Cada línea se lee una vez, al cerrarse."""
        text = _paired(self.current) if self._surrogates else self.current
        return self._clean.read(text) if partial else self._clean.whole(text)[0]

    def _emit_missing(self, final: bool = False, begun: bool = True) -> str:
        """`begun`: el `final` sigue a lo que ya se había visto de este mensaje."""
        current = self._shown(partial=not final)
        if not current and not (final and self._held):
            return ""
        if self._new_message:
            return self._emit_new(current, final and not begun)
        if self._doubt is not None and not self._follows(current, self._doubt):
            self._open_message(self._doubt)
            return self._emit_new(current, False)
        hit = _tail(self.emitted, current) or _tail(self.all_out, current)
        if hit is None and self._multi:
            logger.info(_MULTI_FINAL_MSG)
            return ""
        if hit is None and final:
            hit = self._last_said(current)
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
        self._doubt = None
        self.emitted = current
        self.all_out += out
        return out

    def _last_said(self, final: str) -> tuple[str, str] | None:
        """Lo que falta de un `final` que trae solo el último de los mensajes que los deltas juntaron."""
        for gap in re.finditer(MESSAGE_SEPARATOR, self.all_out):
            at = gap.end()
            if final.startswith(self.all_out[at:at + 40]) and final.startswith(self.all_out[at:]):
                return "ok", final[len(self.all_out) - at:]
        return None

    def _emit_new(self, current: str, unknown: bool) -> str:
        """El texto del mensaje nuevo, separado del anterior; o un snapshot acumulado, que lo sigue.
        `unknown`: un `final` del que no se había visto nada; si no casa, no se sabe de qué mensaje es."""
        held, self._held = self._held, ""
        hit = _tail(self.all_out + held, current) if current else None
        follows = hit is not None and hit[0] == "ok"
        if not current or (unknown and not follows):
            logger.info(_MULTI_FINAL_MSG)
            self.all_out += held
            return held
        self._new_message = False
        out = held + (hit[1] if hit is not None and follows else self._gap(self.all_out + held) + current)
        self.emitted = current
        self.all_out += out
        return out

    def _starts_message(self, snapshot: str) -> bool:
        """Un snapshot sin `replace` que no sigue ni a lo emitido ni a todo lo dicho: otro
        mensaje de asistente del run (OpenClaw manda `replace:true` en toda reescritura)."""
        text = DeliveryText().read(_paired(snapshot))
        held = self._unsaid()
        return bool(text) and bool(self.all_out or held) and not self._new_message and not self._follows(text, held)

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
            begun = bool(self.current) and (not snapshot or snapshot.startswith(self.current))
            if has_snapshot and (snapshot or delta is None):
                self._set(snapshot)
            elif delta:
                self._set(delta, append=True)
            out = self._emit_missing(final=True, begun=begun)
            self.reset()
            return out

        if state not in (None, "delta"):
            # Otros estados (status, aborted, error...) solo conservan el comportamiento
            # legacy de deltaText: nunca emiten cola a partir de `message`.
            if not delta:
                return ""
            self._set(delta, append=True)
            return self._emit_missing()

        replace = payload.get("replace") is True
        ended = ""
        if replace:
            text = snapshot if has_snapshot else delta or ""
            whole = self._whole if self.current and self._whole.startswith(self.current) else ""
            if "[[" in whole[len(self.current):]:
                whole = ""  # etiquetas internas de OpenClaw, que `chat` no trae: lo que falte queda para el `final`
            # Con la conexión llena, el vaciado no llega: OpenClaw lo junta con el `replace` del siguiente.
            # shortcut: sin herramienta en medio, si los dos empiezan igual no se nota que es otro; haría falta
            # un id de mensaje en `chat`.
            same = text.startswith(self.current) and (whole.startswith(text) or text.startswith(whole))
            if not text or (whole and (self._emptied or not same)):
                self._whole, self._emptied = "", True
                if whole:
                    self._set(whole)
                    ended = self._emit_missing(final=True)
            if not text:
                return ended
            if self._emptied:
                has_snapshot, snapshot = True, text
        replace = replace and not self._emptied
        if has_snapshot:
            self._emptied = False
            if replace:
                self._doubt = None
            elif self.current and not snapshot.startswith(self.current):
                if self._new_message or self._is_other() or self._starts_message(snapshot):
                    self.new_message()
                elif self._doubt is None:
                    self._doubt = self._unsaid()
                    self._note_end()
            self._set(snapshot)  # autoritativo: ya incluye deltaText
        elif delta is not None and replace:
            self._set(delta)
        elif delta:
            self._set(delta, append=True)
        else:
            return ended
        return ended + self._emit_missing()
