"""Las superficies vigentes de cada conversación y sus respuestas (`fogar.ui` v1, fase C).

El agente pinta con la herramienta `ui_show`, que atiende el propio gateway (`ToolCalls`): la
superficie ya validada (`ui.parse_surface`) se guarda aquí y se publica a cada aparato que ve la
conversación (`ConversationChannel.publish_surface`, adaptada con `ui.for_client`).

Una persona contesta un bloque `options` o `approval` con `POST /conversations/{id}/ui-actions`:
`answer` comprueba que la superficie sigue vigente, que el bloque existe y no tiene respuesta, y que
lo elegido es de sus opciones; lo apunta en `answers` y devuelve el texto que se manda al agente
como mensaje de esa persona (etiquetas, nunca `value` ni ids). Todo síncrono: entre comprobar y
apuntar no hay `await`, así que un bloque se contesta una sola vez.

Vive en memoria y acotado (`MAX_PER_CONVERSATION`, `MAX_CONVERSATIONS`; sale lo más viejo): un
reinicio del gateway las pierde y una pregunta perdida se contesta escribiendo (decisión de Sito,
2026-12-06). Las superficies guardadas no se modifican nunca: cada cambio es un dict nuevo, así
que lo ya publicado no cambia por debajo.
"""

from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from fogar_gateway.services import ui
from fogar_gateway.services.authz import ACTIONS
from fogar_gateway.services.authz.declare import publishes
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.tools.catalog import UI_SHOW, ToolSpec

if TYPE_CHECKING:
    from fogar_gateway.services.channel import ChannelHub

MAX_PER_CONVERSATION = 20
# Una superficie guardada ronda los 14 KB como mucho (`text` duplica el contenido): 50 por 20 son
# unos 14 MB en el peor caso (revisión de seguridad de la fase C1).
MAX_CONVERSATIONS = 50
APPROVE, REJECT = "approve", "reject"
_DECISION_TEXT = {APPROVE: "Aprobado", REJECT: "Rechazado"}

# Lo que ve el agente de `ui_show`: el schema del contrato sin lo que escribe el gateway.
_INPUT_SCHEMA = {
    **{k: v for k, v in ui.SCHEMA.items() if k not in ("$schema", "$id", "title", "description")},
    "properties": {
        k: v for k, v in ui.SCHEMA["properties"].items() if k not in ("text", "answers")
    },
}
UI_SHOW_SPEC = ToolSpec(
    name=UI_SHOW,
    description=(
        "Show a surface in this conversation's chat: markdown, options (a question with buttons), "
        "approval, steps or a card. Returns at once; when the person taps an option or approves, "
        "their choice arrives as a new message from them, like anything they type. Voice-only "
        "devices do not see surfaces: keep the essential question in your text reply too. A new "
        "surface with the same surfaceId replaces the old one (use it to update steps). In "
        "markdown, only [text](https://host/...) links; never `a<b`, `][`, `]:` or `![`. An "
        "approval is a question, not an authorization: anyone who can write in this "
        "conversation may answer it."
    ),
    input_schema=_INPUT_SCHEMA,
    confirm=False,
    timeout_s=5,
    level="read",  # solo pinta en el chat de su conversación; no toca nada fuera
)


class ActionInvalid(ValueError):
    """La respuesta no vale. `reason`: `surface_not_found`, `block_not_found`, `already_answered`,
    `not_answerable` o `invalid_answer`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _block(surface: dict[str, Any], block_id: str) -> dict[str, Any] | None:
    for b in surface["blocks"]:
        for candidate in (b, b.get("child")):
            if candidate is not None and candidate["id"] == block_id:
                return candidate
    return None


def _one_line(text: str) -> str:
    """Un texto del agente citado en la respuesta: una línea y sin sus comillas, para que una
    pregunta o etiqueta no pueda cerrar la cita y añadir otra respuesta que nadie dio."""
    return " ".join(text.split()).replace("«", '"').replace("»", '"')


def _answer_of(
    block: dict[str, Any], values: list[str] | None, decision: str | None
) -> tuple[list[str], str]:
    """Lo que se apunta en `answers` y el texto para el agente; `ActionInvalid` si no vale."""
    if block["type"] == "options" and values is not None and decision is None:
        labels = {o["value"]: o["label"] for o in block["options"]}
        chosen = [o["value"] for o in block["options"] if o["value"] in values]  # en su orden
        many = block.get("multiSelect", False)
        if not values or len(set(values)) != len(values) or len(chosen) != len(values):
            raise ActionInvalid("invalid_answer")
        if len(chosen) > 1 and not many:
            raise ActionInvalid("invalid_answer")
        picked = ", ".join(_one_line(labels[v]) for v in chosen)
        return chosen, f"«{_one_line(block['prompt'])}» → {picked}"
    if block["type"] == "approval" and decision in _DECISION_TEXT and values is None:
        return [decision], f"«{_one_line(block['title'])}» → {_DECISION_TEXT[decision]}"
    if block["type"] in ("options", "approval"):
        raise ActionInvalid("invalid_answer")
    raise ActionInvalid("not_answerable")


class SurfaceStore:
    def __init__(self) -> None:
        self._by_conversation: OrderedDict[str, OrderedDict[str, dict[str, Any]]] = OrderedDict()

    def put(self, conversation_id: str, surface: dict[str, Any]) -> dict[str, Any]:
        """Guarda la superficie (de `parse_surface`), sin respuestas, y la devuelve como queda.
        La del mismo `surfaceId` se reemplaza entera, respuestas incluidas."""
        stored = {**surface, "answers": {}}
        surfaces = self._by_conversation.pop(conversation_id, None) or OrderedDict()
        surfaces.pop(stored["surfaceId"], None)
        surfaces[stored["surfaceId"]] = stored
        while len(surfaces) > MAX_PER_CONVERSATION:
            surfaces.popitem(last=False)
        self._by_conversation[conversation_id] = surfaces
        while len(self._by_conversation) > MAX_CONVERSATIONS:
            self._by_conversation.popitem(last=False)
        return stored

    def of(self, conversation_id: str) -> list[dict[str, Any]]:
        """Las vigentes de la conversación, la más antigua primero."""
        return list(self._by_conversation.get(conversation_id, {}).values())

    def answer(
        self,
        conversation_id: str,
        surface_id: str,
        block_id: str,
        *,
        values: list[str] | None = None,
        decision: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Apunta la respuesta (una vez por bloque) y devuelve la superficie como queda y el texto
        para el agente. Lanza `ActionInvalid`."""
        surfaces: dict[str, dict[str, Any]] = self._by_conversation.get(conversation_id, {})
        surface = surfaces.get(surface_id)
        if surface is None:  # no existe, ya se reemplazó o salió por antigua
            raise ActionInvalid("surface_not_found")
        block = _block(surface, block_id)
        if block is None:
            raise ActionInvalid("block_not_found")
        if block_id in surface["answers"]:
            raise ActionInvalid("already_answered")
        answer, text = _answer_of(block, values, decision)
        updated = {**surface, "answers": {**surface["answers"], block_id: answer}}
        surfaces[surface_id] = updated
        return updated, text

    def current(self, conversation_id: str, answered: dict[str, Any]) -> dict[str, Any] | None:
        """Cómo está ahora la superficie que se contestó (con las respuestas que llegaron entre
        medias), o None si ya se reemplazó o salió. Misma superficie = mismos `blocks`: cada
        `put` trae una lista nueva y una respuesta la conserva."""
        now = self._by_conversation.get(conversation_id, {}).get(answered["surfaceId"])
        return now if now is not None and now["blocks"] is answered["blocks"] else None

    def undo(self, conversation_id: str, answered: dict[str, Any], block_id: str) -> None:
        """Quita la respuesta de `block_id` si su mensaje no llegó al agente, sin tocar las de
        otros bloques ni una superficie nueva con el mismo `surfaceId`."""
        now = self.current(conversation_id, answered)
        if now is not None:
            answers = {k: v for k, v in now["answers"].items() if k != block_id}
            self._by_conversation[conversation_id][now["surfaceId"]] = {**now, "answers": answers}


@publishes(ACTIONS["conversations.read"])
def publish(hub: "ChannelHub", conversation: Conversation, surface: dict[str, Any]) -> None:
    """La superficie, a cada aparato que ve la conversación (cada uno la recibe adaptada)."""
    hub.get_or_create(conversation).publish_surface(surface)
