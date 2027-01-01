"""How the agent hands over a file in its text. Except where it says so, each case is what OpenClaw 2026.12.22
itself does with that text (`splitMediaFromOutput`, run on 2026-12-31)."""

import json
import random
import time
from pathlib import Path

import pytest

from fogar_gateway.services.openclaw import delivery
from fogar_gateway.services.openclaw.delivery import (
    DeliveryText,
    base_name,
    reply_parts,
    reply_text,
    sent_reply,
    shown_args,
    split_delivery,
)

P = "/srv/a/x.png"
FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures/openclaw_reply_files.json").read_text())

DELIVERS = [
    (f"MEDIA:{P}", "", [P]),
    (f"Hola.\nMEDIA:{P}", "Hola.\n", [P]),
    (f"Hola.\nMEDIA:{P}\nSigo.", "Hola.\nSigo.", [P]),
    (f"MEDIA:{P}\r\nSigo", "Sigo", [P]),
    (f"A\n\nMEDIA:{P}\n\nB", "A\n\n\nB", [P]),
    (f"MEDIA: {P}   ", "", [P]),
    (f"   MEDIA:{P}", "", [P]),
    (f"media:{P}", "", [P]),
    (f'MEDIA:"{P}"', "", [P]),
    ("MEDIA:'/srv/a b/x y.png'", "", ["/srv/a b/x y.png"]),
    ("MEDIA:/srv/a b/x y.png", "", ["/srv/a b/x y.png"]),
    (f"`MEDIA:{P}`", "", [P]),
    (f"MEDIA:`{P}`", "", [P]),
    (f"**MEDIA:{P}**", "", [P]),
    (f"_MEDIA:{P}_", "", [P]),
    (f"```MEDIA:{P}```", "", [P]),
    (f"MEDIA:{P} /srv/a/y.pdf", "", [P, "/srv/a/y.pdf"]),
    (f'MEDIA:"{P}", "/srv/a/y.pdf"', "", [P, "/srv/a/y.pdf"]),
    (f'MEDIA:["{P}","/srv/a/y.pdf"]', "", [P, "/srv/a/y.pdf"]),
    ("MEDIA:x.png", "", ["x.png"]),
    ("MEDIA:~/x.png", "", ["~/x.png"]),
    ("MEDIA:C:\\a\\x.png", "", ["C:\\a\\x.png"]),
    ("MEDIA:/srv/sin_ext", "", ["/srv/sin_ext"]),
    ("MEDIA:https://ejemplo.com/x.png", "", ["https://ejemplo.com/x.png"]),
    ("[x](file:///srv/a/x.png)", "", ["file:///srv/a/x.png"]),
    ("Hola\n[x](sandbox:/srv/a/x.png)\nfin", "Hola\nfin", ["sandbox:/srv/a/x.png"]),
    ("[x](file:///srv/a/x.png) [y](file:///srv/a/y.png)", "", ["file:///srv/a/x.png", "file:///srv/a/y.png"]),
    ("[x](<file:///srv/a/x y.png>)", "", ["file:///srv/a/x y.png"]),
    # OpenClaw takes the line out and refuses the file: the person is told it did not arrive.
    ("MEDIA:/srv/../x.png", "", ["/srv/../x.png"]),
    ("MEDIA:http://127.0.0.1/x.png", "", ["http://127.0.0.1/x.png"]),
    # OpenClaw leaves these as text, path and all; not here.
    (f"- MEDIA:{P}", "", [P]),
    (f"> MEDIA:{P}", "", [P]),
    (f"Dos:\n1. MEDIA:{P}\n2. MEDIA:/srv/a/y.pdf", "Dos:\n1.\n2.", [P, "/srv/a/y.pdf"]),
    (f"**MEDIA:** {P}", "", [P]),
    (f"(MEDIA:{P})", "", [P]),
    ("- MEDIA: informe.pdf", "", ["informe.pdf"]),
    (f"\u200bMEDIA:{P}", "", [P]),
    (f"- [x](file://{P})", "", [f"file://{P}"]),
    (f"[x](file://{P}).", "", [f"file://{P}"]),
    ("[x](file:///srv/a b.png)", "", ["file:///srv/a b.png"]),
    ("- MEDIA:/a" + " " * 9 + "b", "", ["/a" + " " * 9 + "b"]),
    # As OpenClaw does.
    (f"**[x](file://{P})**", "", [f"file://{P}"]),
    (f"_[x](file://{P})_", "", [f"file://{P}"]),
    (f"***[x](file://{P})***", "", [f"file://{P}"]),
    (f"<file://{P}>", "", [f"file://{P}"]),
    (f"[a [b] c](file://{P})", "", [f"file://{P}"]),
    (f"[x\ny](file://{P})\nfin", "fin", [f"file://{P}"]),
    (f"Va:\n[x](\nfile://{P})", "Va:\n", [f"file://{P}"]),
    (f'[x](file://{P} "t")', "", [f"file://{P}"]),
    (f"[x](file://{P}\n)", "", [f"file://{P}"]),
    ("[x](file:///srv/a/x(1).png)", "", ["file:///srv/a/x(1).png"]),
    (f"a\rMEDIA:{P}\rb", "a\rb", [P]),
    (f"\ufeffMEDIA:{P}", "", [P]),
    (f"- uno\n\n    MEDIA:{P}\n- dos", "- uno\n\n- dos", [P]),
    (f"10. uno\n\n      MEDIA:{P}", "10. uno\n\n", [P]),
    (f"- ```\n  a\n  ```\nMEDIA:{P}", "- ```\n  a\n  ```\n", [P]),
    (f"- ```\nMEDIA:{P}", "- ```\n", [P]),
    (f"> ```\n> a\nMEDIA:{P}", "> ```\n> a\n", [P]),
    (f"===\n    MEDIA:{P}", "===\n", [P]),
    ("MEDIA:https://ejemplo.com/x.png y ya", "y ya", ["https://ejemplo.com/x.png"]),
    (f"MEDIA:foto {P}", "foto", [P]),
    ("MEDIA: informe final.pdf", "", ["informe final.pdf"]),
    ("MEDIA:out/x", "", ["out/x"]),
    ("- MEDIA:~pepe/x.png", "", ["~pepe/x.png"]),
]
TEXT = [
    "MEDIA:", "MEDIA: la prensa dice", "Media: 3,5 puntos", f"Usa MEDIA:{P} aquí",
    f"```\nMEDIA:{P}\n```", f"```\nMEDIA:{P}", f"~~~\nMEDIA:{P}\n~~~", f"Así:\n\n    MEDIA:{P}\n",
    f"mira [x](file://{P})", "[x](https://ejemplo.com)", "[ ] pendiente\n[x] hecho", "Hola\n\n- uno\n- dos\n1. tres\n",
    "2025 fue bien", "medio\nmed\n12\n!", "", "\n\n", "**Media** docena", "| a | b |\n|---|---|\n",
    "- **Media:** 7.25", "- Media: 60 km/h", "> Media: 7.25", "1. Media: 7.25", "- Media: TV y/o radio",
    "- Media: informe final.pdf", "- Media: / 10", "- Media: ~60 km/h", "- Media: ~5/10", "**Media:** 7.25", "* _Media_: 7,5", "[nota\nsigue] y ya", "[nota](\nhola)",
    "- Media: ver http", f"- uno\n\n      MEDIA:{P}", f"- ```\n  MEDIA:{P}\n  ```", f"> ```\n> MEDIA:{P}\n> ```",
    # OpenClaw takes these for a file called that; they are a figure, not a path.
    "Media: 7.25", "Media: 60 km/h", "Media: TV y/o radio", "Media: 120/80", "MEDIA: 60 km/h", "MEDIA: 7.25",
]


@pytest.mark.parametrize("text, clean, sources", DELIVERS)
def test_a_delivery_line_goes_with_its_path(text, clean, sources):
    assert split_delivery(text) == (clean, sources)


@pytest.mark.parametrize("text", TEXT)
def test_ordinary_text_stays_as_it_is(text):
    assert split_delivery(text) == (text, [])


@pytest.mark.parametrize("text", [t for t, _, _ in DELIVERS] + TEXT + [f"```\nno\n```\nMEDIA:{P}\nfin"])
def test_a_text_still_arriving_only_grows(text):
    """Cut anywhere: what shows is always the beginning of the final text, so nothing sent is ever taken back."""
    whole, _ = split_delivery(text)
    shown, arriving = "", DeliveryText()
    for cut in range(len(text) + 1):
        now = arriving.read(text[:cut])
        assert now.startswith(shown) and whole.startswith(now), text[:cut]
        assert now == DeliveryText().read(text[:cut])
        assert arriving.whole(text[:cut]) == split_delivery(text[:cut])
        shown = now


LONG = 40_000
SHAPES = [
    "- MEDIA:/a" + " " * LONG + "b", "MEDIA:" + " " * LONG, "MEDIA:" + "/a " * (LONG // 3), "MEDIA:/" + "a" * LONG,
    "MEDIA:/a b" * (LONG // 10), "MEDIA:" + "\"/a\", " * (LONG // 6), "MEDIA:" + "\"" * LONG, "MEDIA:" + "\" ," * (LONG // 3),
    "MEDIA:'" + "a" * LONG, "MEDIA:" + "[" * LONG, "[" * LONG, "[x" * (LONG // 2), "[" + "\\" * LONG, "[a]" * (LONG // 3),
    "[x](" + " " * LONG, "[x](file:/a) " * (LONG // 13), "[x](file:" + "(" * LONG, "[x](file:" + "(a)" * (LONG // 3),
    "[x](file:/a" + " " * LONG + "b", '[x](file:/a "' * (LONG // 13), "<file:" + "a" * LONG, "<" * LONG, ">" * LONG,
    "- " * (LONG // 2), "- " * 999 + "\n" * LONG, "*" * LONG, "* " * (LONG // 2), "_" * LONG, "`" * LONG, "~" * LONG, "#" * LONG, "=" * LONG,
    " " * LONG, "\t" * LONG, "1" * LONG, "1." * (LONG // 2), "\\" * LONG, "\n" * LONG, "\r" * LONG, "[x\n" * (LONG // 3),
    "[x](\n" * (LONG // 5), "[x](file:/a\n" * (LONG // 12), "M" * LONG, "MEDIA:" * (LONG // 6), "a" * LONG, "\u00e1" * LONG,
]


def _seconds(work, text):
    start = time.process_time()
    work(text)
    return time.process_time() - start


@pytest.mark.parametrize("text", SHAPES, ids=lambda t: repr(t[:12]))
def test_no_text_makes_it_slow(text):
    """Ten times what the slowest takes here; what grew with the square of the text took seconds."""
    def arriving(text):
        parts = DeliveryText()
        for cut in range(0, len(text), 100):
            parts.read(text[:cut])

    assert _seconds(split_delivery, text) < 0.5
    assert _seconds(arriving, text) < 1.5


def test_a_line_too_long_for_openclaw_goes_whole():
    """It takes no source over 4096 characters: the line does not show, and the file is said not to have arrived."""
    path = "/srv/" + "a/" * 5000 + "x.png"
    for line in (f"MEDIA:{path}", f"- MEDIA:{path}", f"[x](file://{path})", f"[{'x' * 9000}](file://{path})"):
        text, sources = split_delivery(f"Hola.\n{line}\nfin")
        assert text == "Hola.\nfin" and [base_name(s) for s in sources] == ["x.png"]
        arriving = DeliveryText()
        assert all("srv" not in arriving.read(f"Hola.\n{line}"[:cut]) for cut in range(0, 9000, 7))


def test_a_line_is_read_once(monkeypatch):
    """What arrives costs what is new, not the whole text again."""
    seen = []
    real = delivery._Blocks.code
    monkeypatch.setattr(delivery._Blocks, "code", lambda self, line: seen.append(line) or real(self, line))
    text = "".join(f"linea {i}\n" for i in range(200))
    parts = DeliveryText()
    for cut in range(len(text) + 1):
        parts.read(text[:cut])
    assert len(seen) == 200


def test_a_whole_message():
    history = FIXTURE["background_run_never_delivered"]["history"]
    assert reply_text(history[0]) == ("Ya está.\n", ["/srv/agent/work/informe.pdf"])
    file = {"type": "attachment", "attachment": {}}

    def said(*blocks):
        return reply_text({"content": [{"type": "text", "text": b} if isinstance(b, str) else b for b in blocks]})[0]

    assert said("Va.", file, "Y sigo.") == "Va.\nY sigo."
    assert said("Va.\n", file, "Y sigo.") == "Va.\nY sigo."
    assert said(file, "Y sigo.") == "Y sigo."
    assert said("una ", "sola") == "una sola"
    assert said({"type": "audio"}, "Audio reply") == ""
    assert said("Audio reply") == "Audio reply"
    assert reply_text({"content": f"Hola\nMEDIA:{P}"}) == ("Hola\n", [P])
    # Each block is read by itself: a line does not start in one and end in the next.
    call = {"type": "toolCall"}
    assert reply_text({"content": [{"type": "text", "text": "Te lo paso."}, call, {"type": "text", "text": f"MEDIA:{P}"}]}) == (
        "Te lo paso.", [P])
    assert said(f"MEDIA:{P}", call, "Listo.") == "Listo."
    assert said("Va.", call, f"MEDIA:{P}\nListo.") == said(f"Va.\nMEDIA:{P}", call, "Listo.") == "Va.\nListo."
    for odd in (None, {}, {"content": 3}, {"content": [3, {"type": "text", "text": 4}]}):
        assert reply_text(odd) == ("", [])


def test_the_length_before_each_block_is_that_of_the_message_cut_there():
    pick = random.Random(7)
    texts = ["Hola.", "Hola.\n", "\nSigo.", "Audio reply", "", " ", "12.", "[x](", "\r", "Media: 9.5", f"MEDIA:{P}", f"\nMEDIA:{P}\nY ya.",
             f"[x](file://{P})", "[a\n", f"b](sandbox:{P})\n", f"```\nMEDIA:{P}\n```", f"1. mEdİa:{P}", f"<\u017fandbox:{P}>", "file:"]
    others = [{"type": t} for t in ("toolCall", "image", "audio", "attachment", "thinking")] + [3, {"type": "text", "text": 4}]
    for _ in range(4000):
        content = [pick.choice(others) if pick.random() < 0.5 else {"type": "text", "text": "".join(pick.choices(texts, k=pick.randint(1, 3)))}
                   for _ in range(pick.randint(0, 8))]
        text, sources, before = reply_parts({"content": content})
        assert (text, sources) == reply_text({"content": content})
        assert before == [len(reply_text({"content": content[:n]})[0]) for n in range(len(content))], content
        for block in content:
            if isinstance(block, dict) and isinstance(said := block.get("text"), str):
                assert split_delivery(said) == DeliveryText().whole(said)


def test_a_message_with_many_tools_is_read_once(monkeypatch):
    read = []
    monkeypatch.setattr(delivery, "split_delivery", lambda text: read.append(text) or (text, []))
    reply_parts({"content": [{"type": "text", "text": "Hola."}, {"type": "toolCall"}] * 50})
    assert len(read) == 50


@pytest.mark.parametrize("source, name", [
    (P, "x.png"), ("C:\\a\\x.png", "x.png"), ("file:///srv/a/x.png", "x.png"), ("x.png", "x.png"),
    ("https://ejemplo.com/a/x.png?token=1#z", "x.png"), ("https://ejemplo.com", ""), ("data:image/png;base64,AA/BB", ""),
    ("/srv/out/grafico---00000000-0000-4000-8000-000000000002.png", "grafico.png"), ("/srv/carpeta/", "carpeta"),
    ("file:///srv/a%2Fmi%20informe.pdf", "mi informe.pdf"), ("sandbox:/srv/mi%20informe.pdf", "mi informe.pdf"),
    ("/srv/100%25.pdf", "100%25.pdf"), ("https://ejemplo.com/f/srv%2Fa%2fx.png?t=1", "x.png"), ("C:%5Ca%5cx.png", "x.png"),
])
def test_the_name_of_a_source(source, name):
    assert base_name(source) == name


def test_the_message_tool_shows_names_and_never_paths():
    args = {"action": "send", "message": f"Toma.\nMEDIA:{P}", "media": P, "otherPath": P, "silent": True,
            "attachments": [{"media": "/srv/a/y.pdf", "name": "y.pdf"}], "mediaUrls": [P]}
    for name in ("message", "mcp__openclaw__message"):
        shown = shown_args(name, args)
        assert shown == {"action": "send", "message": "Toma.\n", "media": "x.png", "otherPath": "x.png", "silent": True,
                         "attachments": [{"media": "y.pdf", "name": "y.pdf"}], "mediaUrls": ["x.png"]}
    assert shown_args("read", {"path": P}) == {"path": P}  # a tool that works with files says which
    assert shown_args("message", None) is None
    assert "/srv" not in str(shown_args("message", {"attachments": f'[{{"media": "{P}", "caption": "Toma."}}]'}))


def test_what_the_message_tool_just_sent_here():
    def result(**reply):
        return {"phase": "result", "name": "message", "isError": False, "result": {"details": {"sourceReply": reply}}}

    assert sent_reply(result(text="Toma.", mediaUrl=P)) == ("Toma.", [P])
    assert sent_reply(result(text="Dos.", mediaUrl=P, mediaUrls=[P, "/b.csv"])) == ("Dos.", [P, "/b.csv"])
    assert sent_reply(result()) == ("", [])
    assert sent_reply({**result(text="a"), "isError": True}) is None
    assert sent_reply({**result(text="a", mediaUrl=P), "name": "read"}) is None
    for data in ({"phase": "result", "result": "texto"}, {"phase": "result", "result": {"details": {}}}, {"phase": "start"}):
        assert sent_reply(data) is None


def test_what_the_message_tool_sent_through_claude_cli():
    """Its result has no `details`; it comes with its `args`, and the text in the reply."""
    def result(said="Sent visible reply to the current source conversation via internal-ui.", **args):
        return {"phase": "result", "name": "mcp__openclaw__message", "isError": False, "args": args,
                "result": {"content": [{"type": "text", "text": said}]}}

    assert sent_reply(result(action="send", message="Toma.", media=P)) == ("", [P])
    assert sent_reply(result(attachments=[{"media": P}, {"path": "/b.csv"}, 3])) == ("", [P, "/b.csv"])
    assert sent_reply(result(message="Solo texto.")) == ("", [])
    assert sent_reply(result("Sent to telegram.", media=P)) is None
    assert sent_reply({**result(media=P), "isError": True}) is None
    assert sent_reply({**result(media=P), "name": "read"}) is None
    assert sent_reply({**result(media=P), "args": None}) == ("", [])
