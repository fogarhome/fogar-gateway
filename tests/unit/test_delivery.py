"""How the agent hands over a file in its text. Except where it says so, each case is what OpenClaw 2026.12.22
itself does with that text (`splitMediaFromOutput`, run on 2026-12-31)."""

import json
from pathlib import Path

import pytest

from fogar_gateway.services.openclaw.delivery import (
    base_name,
    reply_text,
    sent_reply,
    shown_args,
    shown_result,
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
]
TEXT = [
    "MEDIA:", "MEDIA: la prensa dice", "Media: 3,5 puntos", f"Usa MEDIA:{P} aquí",
    f"```\nMEDIA:{P}\n```", f"```\nMEDIA:{P}", f"~~~\nMEDIA:{P}\n~~~", f"Así:\n\n    MEDIA:{P}\n",
    f"mira [x](file://{P})", "[x](https://ejemplo.com)", "[ ] pendiente\n[x] hecho", "Hola\n\n- uno\n- dos\n1. tres\n",
    "2025 fue bien", "medio\nmed\n12\n!", "", "\n\n", "**Media** docena", "| a | b |\n|---|---|\n",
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
    shown = ""
    for cut in range(len(text) + 1):
        now, _ = split_delivery(text[:cut], partial=True)
        assert now.startswith(shown) and whole.startswith(now), text[:cut]
        shown = now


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
    for odd in (None, {}, {"content": 3}, {"content": [3, {"type": "text", "text": 4}]}):
        assert reply_text(odd) == ("", [])


@pytest.mark.parametrize("source, name", [
    (P, "x.png"), ("C:\\a\\x.png", "x.png"), ("file:///srv/a/x.png", "x.png"), ("x.png", "x.png"),
    ("https://ejemplo.com/a/x.png?token=1#z", "x.png"), ("https://ejemplo.com", ""), ("data:image/png;base64,AA/BB", ""),
    ("/srv/out/grafico---00000000-0000-4000-8000-000000000002.png", "grafico.png"), ("/srv/carpeta/", "carpeta"),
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
    error = f'{{"error":"No.\\nFile not found: {P} (https://ejemplo.com/a/b)"}}'
    assert shown_result("message", error) == '{"error":"No.\\nFile not found: x.png (https://ejemplo.com/a/b)"}'
    assert shown_result("read", P) == P and shown_result("message", None) is None


def test_what_the_message_tool_just_sent_here():
    def result(**reply):
        return {"phase": "result", "name": "message", "isError": False, "result": {"details": {"sourceReply": reply}}}

    assert sent_reply(result(text="Toma.", mediaUrl=P)) == ("Toma.", [P])
    assert sent_reply(result(text="Dos.", mediaUrl=P, mediaUrls=[P, "/b.csv"])) == ("Dos.", [P, "/b.csv"])
    assert sent_reply(result()) == ("", [])
    assert sent_reply({**result(text="a"), "isError": True}) is None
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
