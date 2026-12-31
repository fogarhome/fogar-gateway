"""Files of a message (`services/attachments.py`): kinds by content, limits, names, reading back."""

import base64
import re
import struct
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from fogar_gateway.models.admin_schemas import AttachmentIn
from fogar_gateway.services.attachments import (
    LIMITS,
    AttachmentError,
    accept,
    clean_name,
    find_stored,
    stored_attachments,
)


def png(width=30, height=20, size=0):
    data = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)
    return data + b"\1" * (size - len(data))


def jpeg(width, height):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF" + bytes(10)
    huffman = b"\xff\xc4" + struct.pack(">H", 4) + b"\xff\xc0"  # not a SOF, though it looks like one
    sof2 = b"\xff\xff\xc2" + struct.pack(">HBHH", 17, 8, height, width) + bytes(10)
    return b"\xff\xd8" + app0 + huffman + sof2


def webp(kind, body):
    return b"RIFF" + bytes(4) + b"WEBP" + kind + bytes(4) + body + bytes(12)


def le3(n):
    return struct.pack("<I", n)[:3]


def file(data, name="x.txt", mime="text/plain"):
    return AttachmentIn(name=name, mime=mime, data=base64.b64encode(data).decode())


def refused(*files):
    with pytest.raises(AttachmentError) as e:
        accept(list(files))
    return e.value.status, e.value.detail


@pytest.mark.parametrize("data, mime", [
    (png(640, 480), "image/png"),
    (jpeg(640, 480), "image/jpeg"),
    (webp(b"VP8X", bytes(4) + le3(639) + le3(479)), "image/webp"),
    (webp(b"VP8L", b"\x2f" + struct.pack("<I", 639 | 479 << 14)), "image/webp"),
    (webp(b"VP8 ", b"\0\0\0\x9d\x01\x2a" + struct.pack("<HH", 640, 480)), "image/webp"),
])
def test_an_image_is_known_by_its_content(data, mime):
    (got,) = accept([file(data, "nota.txt", "text/plain")])
    assert got.meta == {"index": 0, "name": "nota.txt", "mime": mime, "size": len(data),
                        "width": 640, "height": 480}
    assert got.frame() == {"type": "image", "mimeType": mime, "fileName": "nota.txt",
                           "content": base64.b64encode(data).decode()}


@pytest.mark.parametrize("name, declared, mime", [
    ("a.txt", "x/y", "text/plain"), ("a.MD", "", "text/markdown"), ("a.csv", "", "text/csv"),
    ("a.json", "", "application/json"), ("sin extension", "text/csv; charset=utf-8", "text/csv"),
])
def test_text_is_utf8_with_a_known_name(name, declared, mime):
    (got,) = accept([file("año".encode(), name, declared)])
    assert got.meta["mime"] == mime and got.frame()["type"] == "file"


@pytest.mark.parametrize("data, name, mime", [
    (b"<svg/>", "a.svg", "text/plain"), (b"<p>", "a.html", "text/plain"), (b"\xff\xfe", "a.txt", "text/plain"),
    (b"a\0b", "a.txt", "text/plain"), (b"PK\3\4", "a.docx", "text/plain"), (b"hola", "a", "text/html"),
    (b"\0\0\0\x18ftypheic", "a.heic", "image/jpeg"), (b"GIF89a", "a.gif", "image/gif"),
    (b"\xff\xd8\xff\xe0\xff\xff", "a.jpg", "image/jpeg"), (png(0, 5), "a.png", "image/png"),
])
def test_anything_else_is_unsupported(data, name, mime):
    assert refused(file(b"ok"), file(data, name, mime)) == (
        422, {"code": "unsupported_attachment", "index": 1})


@pytest.mark.parametrize("data", ["", "@@@", "aGk", "aG k=", "ñ"])
def test_broken_base64_or_an_empty_file(data):
    bad = AttachmentIn(name="a.txt", mime="text/plain", data=data)
    assert refused(bad) == (422, {"code": "invalid_attachment", "index": 0})


@pytest.mark.parametrize("data, name, limit", [
    (png(1201, 10), "a.png", "image_side"), (png(10, 1201), "a.png", "image_side"),
    (png(size=250_001), "a.png", "image_bytes"),
    (b"%PDF-" + bytes(5 * 1024 * 1024), "a.pdf", "pdf_bytes"), (b"x" * 262_145, "a.txt", "text_bytes"),
])
def test_each_limit_says_which_and_how_much(data, name, limit):
    assert refused(file(data, name)) == (
        413, {"code": "attachment_too_large", "limit": limit, "max": LIMITS[limit], "index": 0})


def test_a_big_image_is_too_large_without_reading_its_header():
    for data in (b"\xff\xd8\xff" + b"\xff" * 5_000_000, webp(b"????", bytes(300_000))):
        start = time.perf_counter()
        assert refused(file(data, "a.jpg"))[1]["limit"] == "image_bytes"
        assert time.perf_counter() - start < 0.2


def test_a_name_has_a_maximum():
    file(b"x", "n" * 1024)
    with pytest.raises(ValidationError):
        file(b"x", "n" * 1025)


def test_the_limits_themselves_fit():
    side = accept([file(png(1200, 1200, 250_000), "a.png")])
    assert side[0].meta["size"] == 250_000
    pdf = b"%PDF-" + bytes(5 * 1024 * 1024 - 5)
    assert len(accept([file(pdf, "a.pdf"), file(pdf[: 1024 * 1024], "b.pdf")])) == 2


def test_the_number_of_files_and_their_total():
    assert refused(*[file(b"x")] * 5)[1] == {"code": "attachment_too_large", "limit": "count", "max": 4}
    pdf = file(b"%PDF-" + bytes(3 * 1024 * 1024), "a.pdf")
    assert refused(pdf, pdf)[1] == {
        "code": "attachment_too_large", "limit": "total_bytes", "max": LIMITS["total_bytes"]}


@pytest.mark.parametrize("name, clean", [
    ("../../etc/pa ss.txt", "pa ss.txt"), ("C:\\x\\foto.png", "foto.png"), ("a\nb\u202egnp.txt", "a bgnp.txt"),
    ('a"<x>.txt', "a__x_.txt"), ("", "file"), ("..", "file"), (None, "file"), ("ñandú 😀.txt", "ñandú 😀.txt"),
    ("n" * 300 + ".txt", "n" * 96 + ".txt"), ("x." + "y" * 300, "x." + "y" * 98),
])
def test_clean_name(name, clean):
    assert clean_name(name) == clean


def row(oc_id="m1", run="run-1", role="user", media=()):
    return {"role": role, "content": "", "idempotencyKey": f"{run}:user",
            "__openclaw": {"id": oc_id, "media": list(media)}}


MEDIA = [
    {"url": "file:///etc/passwd", "contentType": "text/plain", "sizeBytes": 1},
    {"url": "media://inbound/a---1.jpg", "contentType": "image/jpeg", "fileName": "../a\u202e.jpg",
     "sizeBytes": 9, "width": 3, "height": 4},
    {"url": "media://inbound/b---2.svg", "contentType": "image/svg+xml", "fileName": "b.svg", "sizeBytes": True},
    "raro",
]


def test_the_web_panel_copy_of_the_limits_matches():
    source = (Path(__file__).parents[2] / "web/src/lib/attachments.ts").read_text()
    block = source.split("export const LIMITS = {")[1].split("}")[0]
    assert {k: int(v) for k, v in re.findall(r"(\w+): (\d+)", block)} == LIMITS


def test_reading_back_keeps_openclaw_s_index_and_cleans_again():
    assert stored_attachments(row(media=MEDIA)) == [
        {"index": 1, "name": "a.jpg", "mime": "image/jpeg", "size": 9, "width": 3, "height": 4},
        {"index": 2, "name": "b.svg", "mime": "application/octet-stream", "size": 0},
    ]
    assert stored_attachments(row(role="assistant", media=MEDIA)) == []
    for odd in (None, {}, {"role": "user", "__openclaw": 3}, {"role": "user", "__openclaw": {"media": 3}}):
        assert stored_attachments(odd) == []


def test_find_by_history_id_send_id_or_while_it_waits():
    waiting = {"role": "user", "__openclaw": {"id": "pending:p1", "media": MEDIA}}
    history = {"messages": [row("m0", "run-0"), row(media=MEDIA)],
               "pendingInputs": {"items": [None, {"runId": "run-2", "message": waiting}]}}
    for message_id, oc_id in (("m1", "m1"), ("run-1", "m1"), ("run-2", "pending:p1"), ("pending:p1", "pending:p1")):
        shape, source, found, by_agent = find_stored(history, message_id, 1)
        assert not by_agent
        assert (shape["name"], source, found) == ("a.jpg", "media://inbound/a---1.jpg", oc_id)
    for message_id, index in (("m1", 0), ("m1", 9), ("m1", -1), ("m0", 1), ("otro", 1)):
        assert find_stored(history, message_id, index) is None
    assert find_stored({}, "m1", 1) is None
    history["messages"][1]["display"] = False  # not in the history a client reads
    assert find_stored(history, "m1", 1) is None
