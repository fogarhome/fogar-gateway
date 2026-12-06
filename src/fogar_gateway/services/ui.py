"""Superficies de UI del chat (`fogar.ui` v1): validación y texto de respaldo.

El contrato es `protocol/ui/v1.schema.json`, con sus fixtures en `protocol/ui/fixtures/`; lo
copian el resto de clientes. Aquí el gateway:

- limpia el texto (surrogates sueltos, controles, bidi e invisibles) antes de validar;
- valida el sobre y luego cada bloque por separado: un bloque inválido o con un `id` repetido se
  descarta entero y los demás siguen; nunca se «arregla»;
- escribe `text`, el respaldo en texto plano para los clientes que no pintan bloques. Nunca lleva
  ids ni `value` de opciones (en voz no se leen callbacks). Los clientes no lo pintan como markdown;
- adapta cada superficie a lo que pinta el aparato (`for_client`), según sus `capabilities`.
"""

import json
import logging
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from fogar_gateway.services.text import without_lone_surrogates

logger = logging.getLogger(__name__)

SCHEMA: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "protocol" / "ui" / "v1.schema.json").read_text()
)
MAX_SURFACE_BYTES = 8192
# Antes de limpiar: la limpieza recorre la entrada entera y puede encoger mucho (millones de U+200B).
MAX_RAW_BYTES = 65536
BLOCK_TYPES = frozenset({"markdown", "options", "approval", "steps", "card"})
# Un aparato anuncia cada bloque que pinta como capacidad `ui1-<tipo>` (handshake o inicio de sesión).
# Una v2 que cambie un bloque usará `ui2-`: un cliente viejo nunca recibe lo que no conoce.
CAPABILITY_PREFIX = "ui1-"

_BLOCKS_ARRAY = {k: v for k, v in SCHEMA["properties"]["blocks"].items() if k != "items"}
_ENVELOPE = Draft202012Validator(
    {**SCHEMA, "properties": {**SCHEMA["properties"], "blocks": _BLOCKS_ARRAY}}
)
_BLOCK = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/block"})

# Controles C0 (salvo \t y \n) y C1, marcas y overrides bidi, separadores U+2028/9, invisibles y
# rellenos que dejan un botón «vacío», y tags U+E00xx y selectores U+E01xx (texto oculto para un LLM;
# rompe banderas de subdivisión y variantes de kanji). ZWJ/ZWNJ y U+FE00-FE0F se quedan: emojis y persa.
_HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\U0000034f\U0000061c\U0000115f\U00001160\U0000180b-\U0000180f"
    r"\U0000200b\U0000200e\U0000200f\U00002028-\U0000202e\U00002060-\U0000206f\U00002800\U00003164"
    r"\U0000feff\U0000ffa0\U0000fff9-\U0000fffb\U00013430-\U0001343f"
    r"\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


class SurfaceInvalid(ValueError):
    """La superficie entera no vale. `reason` es un código corto, sin contenido del agente."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _HIDDEN.sub("", value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def _ids(block: dict[str, Any]) -> list[str]:
    child = block.get("child")
    return [block["id"], *([child["id"]] if child else [])]


def _repeated_value(block: dict[str, Any]) -> bool:
    """Dos opciones con el mismo `value`: la respuesta no diría cuál se pulsó."""
    for b in (block, block.get("child") or {}):
        values = [o["value"] for o in b.get("options", [])]
        if len(set(values)) < len(values):
            return True
    return False


def parse_surface(raw: object) -> dict[str, Any]:
    """La superficie del agente lista para los clientes: `{v, surfaceId, text, blocks}` con solo los
    bloques válidos. Lanza `SurfaceInvalid` si el sobre no vale o no queda ningún bloque."""
    if not isinstance(raw, dict):
        raise SurfaceInvalid("not_object")
    try:
        raw_size = len(json.dumps(raw, separators=(",", ":")))
        surface = _clean(without_lone_surrogates(raw)) if raw_size <= MAX_RAW_BYTES else None
        size = len(json.dumps(surface, ensure_ascii=False, separators=(",", ":")).encode())
    except (RecursionError, ValueError, TypeError):  # anidamiento enorme o valores que no son JSON
        raise SurfaceInvalid("malformed") from None
    if surface is None or size > MAX_SURFACE_BYTES:
        raise SurfaceInvalid("too_large")
    if not _ENVELOPE.is_valid(surface):
        raise SurfaceInvalid("invalid_envelope")
    blocks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, block in enumerate(surface["blocks"]):
        if not _BLOCK.is_valid(block) or _repeated_value(block):
            reason = "invalid_block"
        elif seen.intersection(_ids(block)) or len(set(_ids(block))) < len(_ids(block)):
            reason = "duplicate_id"
        else:
            seen.update(_ids(block))
            blocks.append(block)
            continue
        # Solo el índice y el código: el contenido del bloque es del agente (puede llevar datos).
        logger.warning("Superficie %s: bloque %d descartado (%s)", surface["surfaceId"], i, reason)
    if not blocks:
        raise SurfaceInvalid("no_valid_blocks")
    return {"v": 1, "surfaceId": surface["surfaceId"], "text": fallback_text(blocks), "blocks": blocks}


def _block_text(b: dict[str, Any]) -> str:
    kind = b["type"]
    if kind == "markdown":
        lines = [b["text"]]
    elif kind == "options":
        lines = [b["prompt"], *(f"{n}. {o['label']}" for n, o in enumerate(b["options"], 1))]
    elif kind == "approval":
        lines = [b["title"], b.get("detail", "")]
    elif kind == "steps":
        lines = [b.get("title", "")] + [
            f"- [{'x' if s['status'] == 'completed' else ' '}] {s['label']}"
            + (" …" if s["status"] == "in_progress" else "")
            for s in b["items"]
        ]
    else:  # card
        lines = [b["title"], _block_text(b["child"]) if "child" in b else ""]
    return "\n".join(line for line in lines if line)


def fallback_text(blocks: list[dict[str, Any]]) -> str:
    """Texto plano determinista de unos bloques ya validados (un párrafo por bloque)."""
    return "\n\n".join(_block_text(b) for b in blocks)


def supported_blocks(capabilities: Iterable[str] | None) -> frozenset[str]:
    """Los tipos de bloque que pinta un aparato, de sus `capabilities` (`ui1-markdown`…)."""
    return BLOCK_TYPES.intersection(
        c.removeprefix(CAPABILITY_PREFIX) for c in capabilities or () if c.startswith(CAPABILITY_PREFIX)
    )


def for_client(surface: dict[str, Any], supported: frozenset[str]) -> dict[str, Any] | None:
    """La superficie (ya de `parse_surface`) tal como la recibe un aparato que pinta `supported`.

    - Pinta todos sus bloques (también el hijo de una card): la superficie tal cual.
    - Le falta alguno: `blocks` vacío y el aparato enseña `text`. Todo o nada a propósito: mezclar
      bloques y trozos de respaldo descolocaría la superficie, y pintar el respaldo como markdown
      se saltaría el filtro de enlaces (las etiquetas y títulos no lo pasan).
    - No pinta ningún bloque: None; le llega como texto normal, no como superficie.
    """
    if not supported:
        return None
    used = {b["type"] for b in surface["blocks"]} | {
        b["child"]["type"] for b in surface["blocks"] if "child" in b
    }
    return surface if used <= supported else {**surface, "blocks": []}
