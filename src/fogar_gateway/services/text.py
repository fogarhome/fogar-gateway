"""Text that cannot be encoded as UTF-8 (G-r3-1) and outside text that is shown as is."""

import json
import re
from typing import Any

# C0 controls (except \t and \n) and C1, bidi marks and overrides, U+2028/9 separators, invisible
# and filler characters, tags and supplementary variation selectors (from `services/ui.py` in
# `feature/chat-ui`). ZWJ/ZWNJ and U+FE00-FE0F stay: emoji and Persian.
_HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\U0000034f\U0000061c\U0000115f\U00001160\U0000180b-\U0000180f"
    r"\U0000200b\U0000200e\U0000200f\U00002028-\U0000202e\U00002060-\U0000206f\U00002800\U00003164"
    r"\U0000feff\U0000ffa0\U0000fff9-\U0000fffb\U00013430-\U0001343f"
    r"\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


def clean_display(value: str, limit: int, *, one_line: bool = True) -> str:
    """Third-party text (a GitHub title, an OpenClaw command) ready to show: no lone surrogates,
    controls, bidi or invisibles, on one line if `one_line`, cut to `limit` characters (with `…`)."""
    text = _HIDDEN.sub("", without_lone_surrogates(value))
    if one_line:
        text = text.replace("\n", " ").replace("\t", " ")
    text = text.strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def without_lone_surrogates(value: Any) -> Any:
    """Quita los surrogates sueltos (`"\\ud800"` escapado en JSON: JSON válido, UTF-8 no) de un
    str o de cualquier valor JSON. Sin sustituto: un emoji partido entre dos snapshots deja el
    primero como prefijo del segundo. Un par válido ya es un solo carácter y no se toca."""
    if isinstance(value, str):
        return value.encode("utf-8", "ignore").decode()
    return json.loads(json.dumps(value, ensure_ascii=False).encode("utf-8", "ignore"))
