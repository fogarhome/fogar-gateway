"""Files a client sends with a message, those of a reply, and how both read back from OpenClaw's history.

The gateway keeps no file: the base64 goes on to `chat.send` and OpenClaw stores it. Here: what is
accepted (by content, never by what the client says it is), the limits, and the public shape
`{index, name, mime, size, width?, height?, error?}`. A file's name and bytes never go to a log or an error."""

import base64
import binascii
import os.path
import re
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from fogar_gateway.models.admin_schemas import AttachmentIn
from fogar_gateway.services.openclaw.delivery import base_name, local_path, reply_text
from fogar_gateway.services.text import clean_display

# Published as they are in `/auth/me` (`attachment_limits`); each key is also the `limit` of its 413.
# The image ones are OpenClaw's: `clawd` loses images over 256 KiB without a word, and anything over
# 1200 px is recompressed and may grow past that (docs/openclaw-protocol.md, 2026-12-28).
LIMITS = {
    "count": 4,
    "total_bytes": 6 * 1024 * 1024,
    "image_bytes": 250_000,
    "image_side": 1200,
    "pdf_bytes": 5 * 1024 * 1024,
    "text_bytes": 256 * 1024,
}
IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_TEXT_BY_EXTENSION = {
    ".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv", ".json": "application/json",
}
_SERVED_TYPES = IMAGE_TYPES | {"application/pdf"} | set(_TEXT_BY_EXTENSION.values())
_INBOUND = "media://inbound/"
_NAME_MAX = 100
# Of one reply, in the history and in its `turn_end`: the same as the Mac's agent takes.
FILES_MAX = 200


class AttachmentError(ValueError):
    """`detail` is the body of the refusal: a stable code, never a name or a byte of the file."""

    def __init__(self, status: int, **detail: Any) -> None:
        super().__init__(detail["code"])
        self.status, self.detail = status, detail


@dataclass(frozen=True)
class Attachment:
    meta: dict[str, Any] = field(repr=False)  # the public shape
    content: str = field(repr=False)  # base64, as it came

    def frame(self) -> dict[str, str]:
        """Its entry in `chat.send`: OpenClaw drops a misspelled field without an error."""
        mime = self.meta["mime"]
        return {
            "type": "image" if mime in IMAGE_TYPES else "file",
            "mimeType": mime, "fileName": self.meta["name"], "content": self.content,
        }


def clean_name(value: object, fallback: str = "file") -> str:
    """A file name safe to show and to pass on: no folders, controls, bidi or markup characters,
    at most `_NAME_MAX` characters with its extension kept."""
    text = value if isinstance(value, str) else ""
    name = re.sub(r'[<>"|:*?]', "_", clean_display(re.split(r"[/\\]", text)[-1], 4096)).strip(". ")
    root, extension = os.path.splitext(name)
    if len(extension) > 10:
        root, extension = name, ""
    return root[: _NAME_MAX - len(extension)] + extension or fallback


def accept(files: list[AttachmentIn]) -> list[Attachment]:
    """The files of one message, checked. Raises `AttachmentError`."""
    if len(files) > LIMITS["count"]:
        raise _too_large("count")
    # The size is known from the base64's length: nothing is decoded over the total.
    if sum(len(f.data) * 3 // 4 - 2 for f in files) > LIMITS["total_bytes"]:
        raise _too_large("total_bytes")
    accepted = [_accept(index, f) for index, f in enumerate(files)]
    if sum(a.meta["size"] for a in accepted) > LIMITS["total_bytes"]:
        raise _too_large("total_bytes")
    return accepted


def _too_large(limit: str, **where: int) -> AttachmentError:
    return AttachmentError(
        413, code="attachment_too_large", limit=limit, max=LIMITS[limit], **where
    )


def _accept(index: int, file: AttachmentIn) -> Attachment:
    try:
        data = base64.b64decode(file.data, validate=True)
    except (binascii.Error, ValueError):  # ValueError: characters outside ASCII
        data = b""
    if not data:
        raise AttachmentError(422, code="invalid_attachment", index=index)
    name = clean_name(file.name)
    meta: dict[str, Any] = {"index": index, "name": name, "mime": "", "size": len(data)}
    image = _image_type(data)
    if image is not None and len(data) > LIMITS["image_bytes"]:  # before walking its header
        raise _too_large("image_bytes", index=index)
    if image is not None and all(sides := _image_size(image, data)):
        mime, (width, height) = image, sides
        if max(width, height) > LIMITS["image_side"]:
            raise _too_large("image_side", index=index)
        meta |= {"width": width, "height": height}
    elif data.startswith(b"%PDF-"):
        mime = "application/pdf"
        if len(data) > LIMITS["pdf_bytes"]:
            raise _too_large("pdf_bytes", index=index)
    elif (text := _text_type(name, file.mime, data)) is not None:
        mime = text
        if len(data) > LIMITS["text_bytes"]:
            raise _too_large("text_bytes", index=index)
    else:
        raise AttachmentError(422, code="unsupported_attachment", index=index)
    return Attachment({**meta, "mime": mime}, file.data)


def _text_type(name: str, declared: str, data: bytes) -> str | None:
    """Text has no signature: it must be UTF-8 and called one of the four kinds (by its extension or,
    with none, its declared type), so an SVG or a web page is not taken for plain text."""
    extension = os.path.splitext(name)[1].lower()
    declared = declared.partition(";")[0].strip().lower()
    mime = _TEXT_BY_EXTENSION.get(extension)
    if mime is None and not extension and declared in _TEXT_BY_EXTENSION.values():
        mime = declared
    if mime is None or b"\0" in data:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return mime


def _image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return "image/webp" if data.startswith(b"RIFF") and data[8:12] == b"WEBP" else None


def _image_size(mime: str, data: bytes) -> tuple[int, int]:
    """`(width, height)` from the header; 0 if it is broken."""
    if mime == "image/jpeg":
        return _jpeg_size(data)
    if mime == "image/webp":
        return _webp_size(data)
    return (_be(data, 16, 4), _be(data, 20, 4)) if data[12:16] == b"IHDR" else (0, 0)


def _be(data: bytes, at: int, size: int) -> int:
    return int.from_bytes(data[at : at + size], "big")


def _le(data: bytes, at: int, size: int) -> int:
    return int.from_bytes(data[at : at + size], "little")


def _jpeg_size(data: bytes) -> tuple[int, int]:
    at = 2
    while at + 9 <= len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:  # fill byte
            at += 1
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # SOFn
            return _be(data, at + 7, 2), _be(data, at + 5, 2)
        else:
            at += 2 + max(_be(data, at + 2, 2), 2)
    return 0, 0


def _webp_size(data: bytes) -> tuple[int, int]:
    kind = data[12:16]
    if len(data) < 30:
        return 0, 0
    if kind == b"VP8X":
        return _le(data, 24, 3) + 1, _le(data, 27, 3) + 1
    if kind == b"VP8L" and data[20] == 0x2F:
        bits = _le(data, 21, 4)
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        return _le(data, 26, 2) & 0x3FFF, _le(data, 28, 2) & 0x3FFF
    return 0, 0


# -- reading back (`chat.history`) -------------------------------------------------------


# Why a file of a reply cannot be seen: stable codes, in its `error` and as the route's `detail`.
TOO_LARGE = "attachment_too_large"
NOT_ALLOWED = "attachment_not_allowed"
PENDING = "attachment_pending"
_NO_NAME = "archivo"
NOT_DELIVERED = "attachment_not_delivered"
_REFUSED = {
    "unsupported-format": NOT_ALLOWED, "invalid-reference": NOT_ALLOWED, "file-too-large": TOO_LARGE,
}  # OpenClaw's codes; any other did not arrive
# After its run ends OpenClaw still saves its files: half a second, some seconds with the machine busy.
# shortcut: OpenClaw's clock against the gateway's; with minutes between them the answer comes early or late.
_SAVING_MS = 10_000


def _stored(message: object, runs: "Runs | None" = None) -> list[tuple[dict[str, Any], str]]:
    """The files of a history row as `(public shape, OpenClaw's source)`. `index` is the place in
    OpenClaw's own list, which for a person's message keeps the order they were sent in."""
    if not isinstance(message, dict):
        return []
    if message.get("role") == "assistant":
        return _of_reply(message, runs or Runs(None))
    meta = message.get("__openclaw")
    media = meta.get("media") if isinstance(meta, dict) else None
    if message.get("role") != "user" or not isinstance(media, list):
        return []
    out = []
    for index, item in enumerate(media):
        source = item.get("url") if isinstance(item, dict) else None
        if not isinstance(source, str) or not source.startswith(_INBOUND):
            continue
        out.append((_shape(index, item.get("fileName"), item.get("contentType"), item), source))
    return out


def _shape(index: int, name: object, mime: object, sizes: dict, fallback: str = "file") -> dict[str, Any]:
    size, width, height = (sizes.get(k) for k in ("sizeBytes", "width", "height"))
    shape: dict[str, Any] = {
        "index": index,
        "name": clean_name(name, fallback),
        # It may be an SVG or a page: never named as such, since the panel's own origin serves it.
        "mime": mime if isinstance(mime, str) and mime in _SERVED_TYPES else "application/octet-stream",
        "size": size if _natural(size) else 0,
    }
    if _natural(width) and _natural(height):
        shape |= {"width": width, "height": height}
    return shape


def _of_reply(message: dict, runs: "Runs") -> list[tuple[dict[str, Any], str]]:
    """The files OpenClaw saved of a reply and, behind, what its text still hands over: on its way or never
    delivered (`Runs.missing`)."""
    out = _saved(message)
    if (code := runs.missing(message)) is not None:
        for source in dict.fromkeys(map(local_path, reply_text(message)[1])):
            index = None if code == PENDING else len(out)
            out.append((undelivered(source, code) | {"index": index}, ""))
    return out[:FILES_MAX]


def _saved(message: dict) -> list[tuple[dict[str, Any], str]]:
    """The file blocks of a reply; the source is their `artifactId`, "" in one OpenClaw refused."""
    out: list[tuple[dict[str, Any], str]] = []
    content = message.get("content")
    for block in content if isinstance(content, list) else []:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind in ("attachment", "attachment_error"):
            block = block.get("attachment")
        elif kind not in ("image", "audio"):
            continue
        if not isinstance(block, dict):
            continue
        source = block.get("artifactId")
        if kind == "attachment_error":
            code = block.get("code")
            # An address it refuses has no name, only an English sentence.
            name = None if code == "invalid-reference" else block.get("label")
            shape = _shape(len(out), _label(name), block.get("mimeType"), {}, _NO_NAME)
            out.append((shape | {"error": _REFUSED.get(str(code), NOT_DELIVERED)}, ""))
        elif isinstance(source, str) and source:  # without one it is not a file OpenClaw hands out
            name = block.get("alt" if kind == "image" else "fileName" if kind == "audio" else "label")
            shape = _shape(len(out), _label(name), block.get("mimeType"), block, _NO_NAME)
            if shape["size"] > LIMITS["total_bytes"]:
                shape["error"] = TOO_LARGE
            out.append((shape, source))
        elif kind == "attachment" and not block.get("url") and (label := _label(block.get("label"))):
            # A document a cron hands over: OpenClaw keeps its name and nothing to read it with, and it is final
            # (2026.12.22): a reply being saved goes from its line to a block with its id.
            shape = _shape(len(out), label, block.get("mimeType"), {})
            out.append((shape | {"error": NOT_DELIVERED}, ""))
    return out


def _label(value: object) -> str:
    return base_name(value) if isinstance(value, str) else ""


def undelivered(source: str, code: str = PENDING) -> dict[str, Any]:
    """A file the agent handed over and OpenClaw has not saved: its name, never its path."""
    return {
        "index": None, "name": delivered_name(source), "mime": "application/octet-stream",
        "size": 0, "error": code,
    }


class Runs:
    """What a history says of its runs, to tell a file on its way from one that never arrived. `going`: the
    runs the gateway knows are not over."""

    def __init__(self, rows: object, going: Collection[str] = (), now_ms: float | None = None) -> None:
        self._going = going
        self._now = time.time() * 1000 if now_ms is None else now_ms
        self._saved: dict[object, float] = {}
        self._stopped: set[object] = set()
        for row in rows if isinstance(rows, list) else []:
            meta = row.get("__openclaw") if isinstance(row, dict) else None
            if not isinstance(meta, dict) or not isinstance(run_id := meta.get("runId"), str):
                continue
            if row.get("openclawAbort"):
                self._stopped.add(run_id)
            saved = meta.get("recordTimestampMs")
            if isinstance(saved, (int, float)):
                self._saved[run_id] = max(saved, self._saved.get(run_id, 0))

    def missing(self, message: dict) -> str | None:
        """Why what its text still hands over is not there; None if its turn was stopped: nothing to say."""
        meta = message.get("__openclaw")
        meta = meta if isinstance(meta, dict) else {}
        saved: Any
        if isinstance(run_id := meta.get("runId"), str):
            saved = self._saved.get(run_id, 0)
        else:  # the reply of a cron names none
            run_id, saved = None, meta.get("recordTimestampMs")
        if message.get("openclawAbort") or run_id in self._stopped:
            return None
        if run_id in self._going or (isinstance(saved, (int, float)) and self._now - saved < _SAVING_MS):
            return PENDING
        return NOT_DELIVERED


def _natural(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def stored_attachments(message: object, runs: Runs | None = None) -> list[dict[str, Any]]:
    return [shape for shape, _ in _stored(message, runs)]


def delivered_name(source: str) -> str:
    """The name a client sees of what the agent hands over."""
    return clean_name(base_name(source), _NO_NAME)


def files_of_turn(
    rows: object, run_id: str | None, ids: Collection[str | None]
) -> tuple[list[dict[str, Any]], set[str], str | None]:
    """What the history has of a turn, by its run or by the rows it was seen in: its files saved so far (as in
    `turn_end`, with their `message_id`), the rows OpenClaw is done with, and its last row with text."""
    files: list[dict[str, Any]] = []
    done: set[str] = set()
    last_text = None
    for row in rows if isinstance(rows, list) else []:
        meta = row.get("__openclaw") if isinstance(row, dict) else None
        if not isinstance(meta, dict) or row.get("role") != "assistant" or row.get("display") is False:
            continue
        oc_id = meta.get("id")
        if not isinstance(oc_id, str) or not (oc_id in ids or (run_id is not None and meta.get("runId") == run_id)):
            continue
        text, waiting = reply_text(row)
        if text.strip():
            last_text = oc_id
        if not waiting:
            done.add(oc_id)
        files += [{"message_id": oc_id, **shape} for shape, _ in _saved(row)]
    return files, done, last_text


def served_type(name: str, data: bytes) -> str:
    """What a file is by its bytes, among those that open: the type OpenClaw says may be a lie, and an image
    opens inside the page."""
    if (image := _image_type(data)) is not None:
        return image
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return _text_type(name, "", data) or "application/octet-stream"


def find_stored(
    history: dict, message_id: str, index: int, going: Collection[str] = ()
) -> tuple[dict[str, Any], str, str, bool] | None:
    """`(public shape, source, OpenClaw's message id, whether it is of a reply)` of file `index` of a message still in
    `history` (said, or waiting in `pendingInputs`). `message_id`: its history id or, a person's, its send's
    (`idempotencyKey` `"<runId>:user"`). A file still on its way has no index: any asks for it."""
    said, pending = history.get("messages"), history.get("pendingInputs")
    items = pending.get("items") if isinstance(pending, dict) else None
    rows = [(row, None) for row in said] if isinstance(said, list) else []
    if isinstance(items, list):
        rows += [(i.get("message"), i.get("runId")) for i in items if isinstance(i, dict)]
    runs = Runs(said, going)
    for row, run_id in rows:
        meta = row.get("__openclaw") if isinstance(row, dict) else None
        if not isinstance(meta, dict) or row.get("display") is False:
            continue
        if not isinstance(oc_id := meta.get("id"), str):
            continue
        keys = (row.get("idempotencyKey"), meta.get("idempotencyKey"))
        if message_id in (oc_id, run_id) or f"{message_id}:user" in keys:
            for shape, source in _stored(row, runs):
                if shape["index"] in (index, None):
                    return shape, source, oc_id, row.get("role") == "assistant"
    return None
