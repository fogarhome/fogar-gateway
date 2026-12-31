"""Safe logging helpers for secrets and credentials."""

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any, Literal


def fingerprint_key(value: str) -> str:
    """Return a non-reversible eight-character SHA-256 fingerprint."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def pin_websockets_logging() -> None:
    """`websockets` a DEBUG vuelca cabeceras (`xi-api-key`) y cada frame de texto (el `connect`
    de OpenClaw lleva el token): se fija el logger en INFO como mínimo. Idempotente; nunca baja un nivel ya más alto."""
    for name in ("websockets", "websockets.client"):
        lg = logging.getLogger(name)
        lg.setLevel(max(lg.level, logging.INFO))


_STD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName", "color_message"}
_TEXT_FORMAT = "%(asctime)s | %(name)s | %(levelname)s | %(message)s"
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


class JsonFormatter(logging.Formatter):
    """Una línea JSON por registro; los `extra` van como campos de primer nivel."""

    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        data.update({k: v for k, v in record.__dict__.items() if k not in _STD_ATTRS})
        return json.dumps(data, default=str, ensure_ascii=False)


class HealthzAccessFilter(logging.Filter):
    """Quita del log de acceso de uvicorn las sondas de liveness (`/healthz`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) >= 3 and args[2] == "/healthz")


class WebSocketFrameFilter(logging.Filter):
    """Drops what `websockets` writes to `uvicorn.error` at DEBUG for each frame and handshake
    header (`< TEXT '{"token": "…`, `< authorization: …`): the start of the first frame of
    `/ws/stream` is the credential, and uvicorn's `--log-level debug` would print it (#339).
    The rest of uvicorn's DEBUG output stays."""

    _FORMATS = frozenset({"< %s", "> %s", "< %s: %s", "> %s: %s"})

    def filter(self, record: logging.LogRecord) -> bool:
        return not (
            record.levelno == logging.DEBUG
            and isinstance(record.msg, str)
            and record.msg in self._FORMATS
        )


class HaEntityAccessFilter(logging.Filter):
    """Quita el `entity_id` del log de acceso de uvicorn (#464): es contenido de Home Assistant
    y va en la URL de `/home/ha/entities/…/actions` y `/home/ha/policies/…`; y el nombre de un grupo
    de conversaciones (`/conversations/groups/…`). Todo lo que sigue
    al prefijo se enmascara (el id puede traer barras) y la query se quita, sea cual sea el
    estado de la respuesta. Nunca descarta el registro."""

    _MASKS = (
        ("/home/ha/entities/", "/home/ha/entities/-/actions"),
        ("/home/ha/policies/", "/home/ha/policies/-"),
        # The name of a conversation group (user text) in `PATCH`/`DELETE /conversations/groups/…`.
        ("/conversations/groups/", "/conversations/groups/-"),
    )

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            for prefix, masked in self._MASKS:
                if args[2].startswith(prefix):
                    record.args = (*args[:2], masked, *args[3:])
                    break
        return True


def configure_logging(fmt: Literal["text", "json"]) -> None:
    formatter: logging.Formatter = (
        JsonFormatter() if fmt == "json" else logging.Formatter(_TEXT_FORMAT)
    )
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # httpx logs every URL at INFO: the one of an attachment carries its file name. httpcore, the headers of
    # the answer at DEBUG, which carry it too.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if fmt == "json":
        # uvicorn configura sus loggers antes de importar la app: reasigna su formatter.
        for name in _UVICORN_LOGGERS:
            for h in logging.getLogger(name).handlers:
                h.setFormatter(formatter)
    uvicorn_error = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, WebSocketFrameFilter) for f in uvicorn_error.filters):
        uvicorn_error.addFilter(WebSocketFrameFilter())
    access = logging.getLogger("uvicorn.access")
    access.addFilter(HealthzAccessFilter())
    access.addFilter(HaEntityAccessFilter())
