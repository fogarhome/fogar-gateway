import io
import json
import logging
import sys
from datetime import datetime

import pytest

from fogar_gateway.core.logging import (
    HaEntityAccessFilter,
    HealthzAccessFilter,
    JsonFormatter,
    WebSocketFrameFilter,
    configure_logging,
)

_NAMES = ("", "uvicorn", "uvicorn.error", "uvicorn.access")


@pytest.fixture(autouse=True)
def _restore_logging():
    saved = []
    for n in _NAMES:
        lg = logging.getLogger(n)
        saved.append((lg, lg.level, lg.propagate, list(lg.handlers), list(lg.filters)))
    yield
    for lg, level, prop, handlers, filters in saved:
        lg.setLevel(level)
        lg.propagate = prop
        lg.handlers[:] = handlers
        lg.filters[:] = filters


def _record(**extra):
    r = logging.LogRecord("t", logging.INFO, __file__, 1, "hola %s", ("x",), None)
    r.__dict__.update(extra)
    return r


def test_json_formatter_emits_one_valid_json_line():
    meta = {"text_len": 3, "when": datetime(2026, 1, 1), "tags": {"a"}}
    line = JsonFormatter().format(_record(session_id="s1", meta=meta))
    d = json.loads(line)
    assert d["level"] == "INFO" and d["logger"] == "t" and d["msg"] == "hola x"
    assert d["ts"] and d["session_id"] == "s1" and d["meta"]["text_len"] == 3
    assert "\n" not in line


def test_json_formatter_drops_uvicorn_color_message():
    line = JsonFormatter().format(_record(color_message="\x1b[32mhola\x1b[0m"))
    assert "color_message" not in json.loads(line)


def test_json_formatter_includes_exception_in_single_line():
    try:
        raise ValueError("boom")
    except ValueError:
        r = _record()
        r.exc_info = sys.exc_info()
    line = JsonFormatter().format(r)
    assert "ValueError" in json.loads(line)["exc"]
    assert "\n" not in line


def test_healthz_filter_drops_only_healthz():
    f = HealthzAccessFilter()

    def rec(path):
        return logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", "GET", path, "1.1", 200), None,
        )

    assert f.filter(rec("/healthz")) is False
    assert f.filter(rec("/ready")) is True


def test_configure_logging_json_reformats_uvicorn_loggers():
    for n in _NAMES[1:]:
        logging.getLogger(n).addHandler(logging.StreamHandler())
    configure_logging("json")
    for n in _NAMES:
        handlers = logging.getLogger(n).handlers
        assert handlers
        assert all(isinstance(h.formatter, JsonFormatter) for h in handlers)
    assert any(isinstance(f, HealthzAccessFilter) for f in logging.getLogger("uvicorn.access").filters)


def test_configure_logging_text_keeps_current_format():
    configure_logging("text")
    fmt = logging.getLogger().handlers[0].formatter
    assert fmt._fmt == "%(asctime)s | %(name)s | %(levelname)s | %(message)s"


def _access(path, status=200, method="POST"):
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", method, path, "1.1", status), None,
    )


@pytest.mark.parametrize("path, masked", [
    ("/home/ha/entities/light.salon/actions", "/home/ha/entities/-/actions"),
    ("/home/ha/entities/light.salon/actions?x=light.salon", "/home/ha/entities/-/actions"),
    ("/home/ha/entities/light.x%2F..%2Fy/actions", "/home/ha/entities/-/actions"),
    ("/home/ha/entities/light.x/../y/actions", "/home/ha/entities/-/actions"),
    ("/home/ha/entities/lock.entrada", "/home/ha/entities/-/actions"),
    ("/home/ha/entities/", "/home/ha/entities/-/actions"),
    ("/home/ha/policies/lock.entrada", "/home/ha/policies/-"),
    ("/home/ha/policies/lock.entrada?a=lock.entrada", "/home/ha/policies/-"),
    ("/home/ha/policies/a/b", "/home/ha/policies/-"),
    ("/conversations/groups/M%C3%A9dico%2Fsalon", "/conversations/groups/-"),
])
@pytest.mark.parametrize("status", [200, 403, 404, 405, 422, 500])
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_ha_entity_filter_masks_the_entity_id(path, masked, status, fmt):
    record = _access(path, status)
    assert HaEntityAccessFilter().filter(record) is True
    assert record.args == ("127.0.0.1:1", "POST", masked, "1.1", status)
    formatter = JsonFormatter() if fmt == "json" else logging.Formatter("%(name)s | %(message)s")
    line = formatter.format(record)
    assert masked in line and str(status) in line
    for secret in ("salon", "entrada", "light.", "lock.", "%2F", "/../", "dico"):
        assert secret not in line


@pytest.mark.parametrize("path", [
    "/home/ha", "/home/ha/home", "/home/ha/controls", "/home/ha/policies", "/home/ha/policies?x=1",
    "/home/ha/actions?limit=2", "/home/devices/abc", "/ready", "/conversations/groups",
])
def test_ha_entity_filter_leaves_other_paths(path):
    record = _access(path, method="GET")
    assert HaEntityAccessFilter().filter(record) is True
    assert record.args == ("127.0.0.1:1", "GET", path, "1.1", 200)


def test_ha_entity_filter_ignores_other_shapes():
    f = HaEntityAccessFilter()
    for args in (None, ("x",), {"a": 1}, ("a", "GET", 7, "1.1", 200)):
        r = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, "m", None, None)
        r.args = args
        assert f.filter(r) is True and r.args == args


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_configure_logging_masks_entities_and_still_drops_healthz(fmt, capsys):
    access = logging.getLogger("uvicorn.access")
    access.addHandler(logging.StreamHandler())
    configure_logging(fmt)
    assert any(isinstance(f, HaEntityAccessFilter) for f in access.filters)
    assert any(isinstance(f, HealthzAccessFilter) for f in access.filters)
    assert access.filter(_access("/healthz", method="GET")) is False
    access.handle(_access("/healthz", method="GET"))
    access.handle(_access("/home/ha/entities/light.salon/actions"))
    access.handle(_access("/home/ha/policies/lock.entrada", method="PUT"))
    err = capsys.readouterr().err
    assert "/home/ha/entities/-/actions" in err and "/home/ha/policies/-" in err
    assert "salon" not in err and "entrada" not in err and "healthz" not in err


def test_websocket_frames_and_headers_never_reach_the_uvicorn_log():
    """#339: `websockets` logs each frame to `uvicorn.error` at DEBUG; the first one of
    `/ws/stream` carries the credential."""
    from websockets.frames import Frame, Opcode
    from websockets.protocol import State
    from websockets.server import ServerProtocol

    configure_logging("text")
    uvicorn_error = logging.getLogger("uvicorn.error")
    uvicorn_error.setLevel(logging.DEBUG)
    out = io.StringIO()  # configure_logging replaced the root handlers (caplog's among them)
    uvicorn_error.addHandler(logging.StreamHandler(out))
    handshake = b'{"protocol": 5, "token": "s3cr3t-credential-0123456789abcdefghij"}'
    protocol = ServerProtocol(logger=uvicorn_error)
    protocol.state = State.OPEN
    protocol.receive_data(Frame(Opcode.TEXT, handshake).serialize(mask=True))
    uvicorn_error.debug("< %s: %s", "authorization", "Bearer s3cr3t")
    uvicorn_error.debug("kept: %s", "other DEBUG output")

    assert "s3cr3t" not in out.getvalue()
    assert "kept: other DEBUG output" in out.getvalue()


def test_configure_logging_installs_the_frame_filter_once():
    configure_logging("text")
    configure_logging("text")
    filters = logging.getLogger("uvicorn.error").filters
    assert sum(isinstance(f, WebSocketFrameFilter) for f in filters) == 1


def test_frame_filter_tolerates_a_record_whose_msg_is_not_a_string():
    record = logging.LogRecord("uvicorn.error", logging.DEBUG, __file__, 1, {"a": 1}, None, None)
    assert WebSocketFrameFilter().filter(record) is True  # an unhashable msg must not raise
