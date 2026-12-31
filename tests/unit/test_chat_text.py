"""ChatTextTracker / missing_tail (#241, #243): every tracker case lives here.

The stream (`stream_response`) and push (`deliver_push`) wiring keep two tests each, in
tests/integration/test_openclaw_real_ws.py and tests/unit/test_bridge_push.py.
"""

import json
import logging
import random
import time
from functools import partial
from pathlib import Path

import pytest

from fogar_gateway.services.openclaw.chat_text import ChatTextTracker, missing_tail
from fogar_gateway.services.openclaw.delivery import split_delivery


def _m(text):
    return {"role": "assistant", "content": [{"type": "text", "text": text}]}


def _delta(text, message=None, replace=False):
    p = {"state": "delta", "deltaText": text}
    if message is not None:
        p["message"] = _m(message)
    if replace:
        p["replace"] = True
    return p


def _final(text):
    return {"state": "final", "message": _m(text)}


# ── missing_tail ──────────────────────────────────────────────────────────────


def test_missing_tail_policy():
    assert missing_tail("1, 2, 3,", "1, 2, 3, 4, 5") == " 4, 5"
    assert missing_tail("", "todo") == "todo"
    assert missing_tail("igual", "igual") == ""
    assert missing_tail(" Hola", "Hola mundo") == " mundo"
    assert missing_tail("abc", "xyz") == "xyz"
    assert missing_tail("algo", "") == ""


def test_real_divergence_still_emits_full_with_warning(caplog):
    caplog.set_level(logging.DEBUG)
    assert missing_tail("abc", "xyz") == "xyz"
    assert "diverges" in caplog.text


def test_whitespace_only_emitted_does_not_warn(caplog):
    caplog.set_level(logging.DEBUG)
    assert missing_tail("  ", "Hola") == "Hola"
    assert "diverges" not in caplog.text
    t = ChatTextTracker()
    t.feed({"state": "delta", "deltaText": "\n"})
    assert t.feed(_final("Hola")) == "Hola"
    assert "diverges" not in caplog.text


# ── #241: full text only in `final` ───────────────────────────────────────────


def test_final_without_any_delta_emits_full_text():
    assert ChatTextTracker().feed(_final("Hola completo")) == "Hola completo"


def test_final_with_trimmed_leading_space_emits_only_suffix():
    t = ChatTextTracker()
    assert t.feed({"state": "delta", "deltaText": " Hola"}) == " Hola"
    assert t.feed(_final("Hola mundo")) == " mundo"


def test_completely_different_final_is_emitted_in_full():
    t = ChatTextTracker()
    t.feed({"state": "delta", "deltaText": "abc"})
    assert t.feed(_final("xyz")) == "xyz"


@pytest.mark.parametrize(
    "final",
    [
        {"state": "final"},
        {"state": "final", "message": {"role": "assistant", "content": [{"type": "image"}]}},
    ],
    ids=["no_message", "no_text_parts"],
)
def test_final_without_usable_message_emits_nothing(final):
    t = ChatTextTracker()
    assert t.feed({"state": "delta", "deltaText": "Hola"}) == "Hola"
    assert t.feed(final) == ""


def test_string_content_is_accepted():
    final = {"state": "final", "message": {"role": "assistant", "content": "texto plano"}}
    assert ChatTextTracker().feed(final) == "texto plano"


def test_diverge_warns_without_content(caplog):
    caplog.set_level(logging.DEBUG)
    t = ChatTextTracker()
    t.feed({"state": "delta", "deltaText": "PRIVADO uno"})
    assert t.feed(_final("PRIVADO dos")) == "PRIVADO dos"
    assert "diverges" in caplog.text
    assert "PRIVADO" not in caplog.text


# ── #243: delta / replace / snapshot ──────────────────────────────────────────


def test_captured_sequence():
    t = ChatTextTracker()
    out = [
        t.feed(_delta("1, 2, 3,", "1, 2, 3,")),
        t.feed(_delta("", "", replace=True)),
        t.feed(_final("1, 2, 3, 4, 5")),
    ]
    assert out == ["1, 2, 3,", "", " 4, 5"]


def test_no_duplicate_after_empty_replace_delta_without_message_and_full_final():
    t = ChatTextTracker()
    out = [
        t.feed(_delta("1, 2, 3,", "1, 2, 3,")),
        t.feed(_delta("", "", replace=True)),
        t.feed(_delta(" 4")),
        t.feed(_final("1, 2, 3, 4, 5")),
    ]
    assert "".join(out) == "1, 2, 3, 4, 5"
    assert out == ["1, 2, 3,", "", " 4", ", 5"]


def test_replace_nonempty_does_not_emit_whole_text_as_addition(caplog):
    caplog.set_level(logging.DEBUG)
    t = ChatTextTracker()
    assert t.feed(_delta("Hola mun", "Hola mun")) == "Hola mun"
    assert t.feed(_delta("Hola, mundo", "Hola, mundo", replace=True)) == "Hola, mundo"
    assert "diverges" in caplog.text
    assert "Hola" not in caplog.text


def test_replace_extending_emitted_emits_only_suffix():
    t = ChatTextTracker()
    t.feed(_delta("Hola", "Hola"))
    assert t.feed(_delta("Hola mundo", "Hola mundo", replace=True)) == " mundo"


def test_first_frame_snapshot_includes_delta_once():
    t = ChatTextTracker()
    assert t.feed(_delta("Hola", "Hola")) == "Hola"
    assert t.feed(_delta(" mundo")) == " mundo"
    assert t.feed(_final("Hola mundo")) == ""


def test_join_mid_run_emits_whole_snapshot():
    assert ChatTextTracker().feed(_delta("mundo", "Hola mundo")) == "Hola mundo"


def test_later_delta_without_message_adds_only_addition():
    t = ChatTextTracker()
    t.feed(_delta("Hola", "Hola"))
    assert t.feed(_delta(" a")) == " a"
    assert t.feed(_delta(" todos")) == " todos"
    assert t.feed(_final("Hola a todos")) == ""


def test_snapshot_only_frame_applies_missing():
    t = ChatTextTracker()
    t.feed(_delta("Hola", "Hola"))
    assert t.feed({"state": "delta", "message": _m("Hola mundo")}) == " mundo"


def test_final_correction_diverges(caplog):
    caplog.set_level(logging.DEBUG)
    t = ChatTextTracker()
    t.feed(_delta("SECRETO uno", "SECRETO uno"))
    assert t.feed(_final("SECRETO dos")) == "SECRETO dos"
    assert "diverges" in caplog.text
    assert "SECRETO" not in caplog.text


def test_replace_empty_delta_does_not_change_emitted():
    t = ChatTextTracker()
    assert t.feed({"state": "delta", "deltaText": "1, 2, 3,"}) == "1, 2, 3,"
    assert t.feed({"state": "delta", "deltaText": "", "replace": True}) == ""
    assert t.feed(_final("1, 2, 3, 4, 5")) == " 4, 5"


def test_reset_between_responses():
    t = ChatTextTracker()
    t.feed(_delta("uno", "uno"))
    t.feed(_final("uno"))
    assert t.feed(_delta("dos", "dos")) == "dos"


def test_final_resets_for_next_response_without_snapshot():
    t = ChatTextTracker()
    assert t.feed(_final("completo")) == "completo"
    assert t.feed({"state": "delta", "deltaText": "otra"}) == "otra"
    assert t.feed(_final("otra")) == ""


def test_all_out_resets_with_tracker():
    t = ChatTextTracker()
    t.feed(_delta("uno", "uno"))
    t.reset()
    assert t.feed(_final("dos")) == "dos"


def test_aborted_and_error_do_not_emit_text_tail():
    for state in ("aborted", "error"):
        t = ChatTextTracker()
        assert t.feed({"state": "delta", "deltaText": "Hola"}) == "Hola"
        assert t.feed({"state": state, "message": _m("Hola mundo")}) == ""


# ── #243: retraction to a strict prefix of what was emitted ──────────────────


def test_final_retracted_to_prefix_emits_nothing(caplog):
    caplog.set_level(logging.DEBUG)
    t = ChatTextTracker()
    assert t.feed({"state": "delta", "deltaText": "SECRETO, mundo. Adios"}) == "SECRETO, mundo. Adios"
    assert t.feed(_final("SECRETO, mundo.")) == ""
    assert "retracted" in caplog.text
    assert "diverges" not in caplog.text
    assert "SECRETO" not in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_replace_retracted_to_prefix_emits_nothing(caplog):
    caplog.set_level(logging.DEBUG)
    t = ChatTextTracker()
    t.feed(_delta("SECRETO, mundo. Adios", "SECRETO, mundo. Adios"))
    assert t.feed(_delta("SECRETO, mundo.", "SECRETO, mundo.", replace=True)) == ""
    assert "diverges" not in caplog.text
    assert "SECRETO" not in caplog.text


def test_growth_after_retraction_emits_only_new_tail():
    t = ChatTextTracker()
    t.feed({"state": "delta", "deltaText": "Hola mundo"})
    assert t.feed({"state": "delta", "deltaText": "Hola", "replace": True}) == ""
    assert t.feed({"state": "delta", "deltaText": " mundo!"}) == "!"


def test_emoji_split_between_two_snapshots_is_not_emitted_twice():
    """G-r3-1 (revisión): «Hola \\ud83d» y luego «Hola 😀 amigo». Sin el surrogate suelto (ni
    sustituto) el primero sigue siendo prefijo del segundo: nada se repite."""
    import json

    from fogar_gateway.services.openclaw.client import _loads_frame

    t = ChatTextTracker()
    first = _loads_frame(json.dumps({"payload": _delta("", message="Hola \ud83d")}))
    second = _loads_frame(json.dumps({"payload": _delta("", message="Hola \U0001f600 amigo")}))
    out = t.feed(first["payload"]) + t.feed(second["payload"])
    assert out == "Hola \U0001f600 amigo"


def test_emoji_split_between_two_delta_texts_is_joined():
    """B-r4-1: la mitad alta espera a su pareja; nada se reemite al llegar el final."""
    t = ChatTextTracker()
    out = [
        t.feed(_delta("Hola ", message="Hola ")),
        t.feed({"state": "delta", "deltaText": "amigo \ud83d"}),
        t.feed({"state": "delta", "deltaText": "\ude00 qué tal"}),
        t.feed({"state": "final", "message": {"content": "Hola amigo \U0001f600 qué tal"}}),
    ]
    assert out == ["Hola ", "amigo ", "\U0001f600 qué tal", ""]
    assert "".join(out).encode()  # UTF-8 válido


def test_loads_frame_keeps_chat_text_halves_but_cleans_the_rest():
    import json

    from fogar_gateway.services.openclaw.client import _loads_frame

    chat = {"sessionKey": "k", "state": "d\ud800", "deltaText": "a\ud83d", "message": {"content": "b\ude00"}}
    frame = _loads_frame(json.dumps({"type": "event", "event": "chat", "payload": chat}))
    assert frame["payload"] == {"sessionKey": "k", "state": "d", "deltaText": "a\ud83d", "message": {"content": "b\ude00"}}
    other = _loads_frame(json.dumps({"type": "res", "payload": {"title": "t\ud800"}}))
    assert other["payload"]["title"] == "t"


@pytest.mark.parametrize("key", ["sessionKey", "runId"])
@pytest.mark.parametrize("event", ["chat", "agent"])
def test_loads_frame_drops_a_frame_whose_routing_key_would_change(key, event):
    """B-r5-1: "k" + surrogate suelto, limpio, sería "k", la clave de otra sesión: la trama se descarta
    (ValueError, que _listen registra solo por tipo) en vez de enrutarse."""
    import json

    from fogar_gateway.services.openclaw.client import _loads_frame

    payload = {"sessionKey": "k", "runId": "r", key: "k\ud800", "deltaText": "hola"}
    with pytest.raises(ValueError):
        _loads_frame(json.dumps({"type": "event", "event": event, "payload": payload}))


@pytest.mark.parametrize(
    "frame",
    [
        {"type": "res", "id": "q\ud800", "ok": True, "payload": {"status": "ok"}},
        {"type": "res", "id": "q", "ok": True, "payload": {"runIds": ["r\ud800"]}},
        {"type": "res", "id": "abc\ud800", "ok": False},  # error sin payload
        {"type": "res", "id": "abc\ud800", "ok": False, "payload": "x"},
    ],
)
def test_loads_frame_drops_a_frame_whose_id_or_run_ids_would_change(frame):
    """B-r6-1: el `id` de la trama y `payload.runIds` también enrutan: si limpiarlos los
    cambiaría, la trama se descarta como con sessionKey/runId."""
    import json

    from fogar_gateway.services.openclaw.client import _loads_frame

    with pytest.raises(ValueError):
        _loads_frame(json.dumps(frame))


def test_loads_frame_rejects_a_payload_that_stops_being_an_object():
    """B-r6-2: "payload" + surrogate suelto, limpio, choca con "payload" y puede dejar un payload no dict:
    ValueError (la vía que _recv_matching y _listen saltan), no AttributeError."""
    from fogar_gateway.services.openclaw.client import _loads_frame

    raw = '{"type": "res", "id": "q", "payload": {"ok": 1}, "payload\\ud800": "x"}'
    with pytest.raises(ValueError):
        _loads_frame(raw)
    # una clave de primer nivel que choca con otra, sin payload objeto
    with pytest.raises(ValueError):
        _loads_frame('{"type": "res", "id": "q", "ok": false, "ok\\ud800": true}')


def test_loads_frame_cleans_a_res_without_payload_when_routing_is_intact():
    from fogar_gateway.services.openclaw.client import _loads_frame

    raw = '{"type": "res", "id": "q", "ok": false, "error": {"message": "m\\ud800"}}'
    assert _loads_frame(raw) == {"type": "res", "id": "q", "ok": False, "error": {"message": "m"}}


def test_loads_frame_binary_chat_keeps_text_halves():
    """B-r5-3: trama binaria (utf-16 con surrogates crudos): deltaText conserva la mitad para
    ChatTextTracker, el resto se limpia y una sessionKey con surrogate descarta la trama."""
    import json

    from fogar_gateway.services.openclaw.client import _loads_frame

    def raw(payload):
        frame = {"type": "event", "event": "chat", "payload": payload}
        return json.dumps(frame, ensure_ascii=False).encode("utf-16", "surrogatepass")

    frame = _loads_frame(raw({"sessionKey": "k", "state": "d\ud800", "deltaText": "a\ud83d"}))
    assert frame["payload"] == {"sessionKey": "k", "state": "d", "deltaText": "a\ud83d"}
    with pytest.raises(ValueError):
        _loads_frame(raw({"sessionKey": "k\ud800", "deltaText": "a"}))


def test_loads_frame_bytes_with_raw_surrogate_are_valid_utf8():
    """C-r4-1: bytes UTF-8 de un surrogate crudo (sin el escape \\ud) también se sanean, sin
    carácter de sustitución."""
    from fogar_gateway.services.openclaw.client import _loads_frame

    frame = _loads_frame(b'{"type": "res", "payload": {"title": "t\xed\xa0\x80"}}')
    assert frame["payload"]["title"] == "t"  # sin U+FFFD ni surrogate


def test_text_without_surrogates_is_not_reencoded(monkeypatch):
    """Revisión r4: sin surrogates no se re-codifica `current` en cada delta (O(n²))."""
    from fogar_gateway.services.openclaw import chat_text

    calls = []
    monkeypatch.setattr(chat_text, "_paired", lambda s: calls.append(s) or s)
    t = ChatTextTracker()
    for word in ("Hola ", "amigo ", "qué tal"):
        t.feed({"state": "delta", "deltaText": word})
    assert calls == []
    t.feed({"state": "delta", "deltaText": " \ud83d"})
    t.feed({"state": "delta", "deltaText": "\ude00"})
    assert len(calls) == 2
    t.feed({"state": "final", "message": {"content": "otro"}})
    assert len(calls) == 2  # un snapshot nuevo sin surrogates


def test_loads_frame_drops_a_payload_that_appears_when_cleaned():
    """B-r7-1: una trama sin "payload" pero con "payload" + surrogate suelto: limpia, aparece un
    payload con su sessionKey y se enrutaría a una sesión ajena. Se descarta (ValueError)."""
    from fogar_gateway.services.openclaw.client import _loads_frame

    raw = '{"type": "event", "event": "agent", "payload\\ud800": {"sessionKey": "agent:x:y"}}'
    with pytest.raises(ValueError):
        _loads_frame(raw)


# ── steer (2026-11-28): un run con dos mensajes de asistente ─────────────────
# OpenClaw (`steer`) metió B en el run de A: la respuesta a B llega bajo el runId de A como
# otro mensaje de asistente y el `final` trae los dos unidos por "\n\n". Nada se emite dos veces.

_A_FULL = "1. Una bomba de calor mueve calor. 2. Fin."
_B = "Una nevera enfría."


def test_steer_second_message_snapshot_is_a_new_message():
    t = ChatTextTracker()
    out = [
        t.feed(_delta("1. Una bomba de", "1. Una bomba de")),
        t.feed(_delta(_B, _B)),  # snapshot del 2.º mensaje: no extiende lo emitido
        t.feed(_final(_A_FULL + "\n\n" + _B)),
    ]
    assert out == ["1. Una bomba de", "\n\n" + _B, ""]


def test_steer_second_message_appends_after_absorb():
    """Sin snapshot del 2.º mensaje (solo deltaText): el aviso del canal (`new_message`, al
    absorber B) es la única señal."""
    t = ChatTextTracker()
    out = [t.feed(_delta("1. Una bomba de", "1. Una bomba de"))]
    t.new_message()
    out += [
        t.feed({"state": "delta", "deltaText": "Una nevera"}),
        t.feed({"state": "delta", "deltaText": " enfría."}),
        t.feed(_final(_A_FULL + "\n\n" + _B)),
    ]
    assert out == ["1. Una bomba de", "\n\nUna nevera", " enfría.", ""]


def test_steer_fully_streamed_final_emits_nothing():
    t = ChatTextTracker()
    out = [t.feed(_delta(_A_FULL, _A_FULL))]
    t.new_message()
    out += [t.feed(_delta(_B, _B)), t.feed(_final(_A_FULL + "\n\n" + _B))]
    assert out == [_A_FULL, "\n\n" + _B, ""]


def test_steer_final_with_missing_tail_of_last_message():
    t = ChatTextTracker()
    t.feed(_delta(_A_FULL, _A_FULL))
    t.new_message()
    assert t.feed(_delta("Una nevera", "Una nevera")) == "\n\nUna nevera"
    assert t.feed(_final(_A_FULL + "\n\n" + _B)) == " enfría."


def test_complete_emits_only_the_missing_tail_of_the_first_message():
    t = ChatTextTracker()
    assert t.feed(_delta("1. Una bomba de", "1. Una bomba de")) == "1. Una bomba de"
    assert t.complete(_A_FULL) == _A_FULL[len("1. Una bomba de") :]
    assert t.complete(_A_FULL) == ""  # otra copia: nada
    t.new_message()
    assert t.feed(_delta(_B, _B)) == "\n\n" + _B
    assert t.complete(_B) == ""  # ya con otro mensaje: nunca
    assert t.feed(_final(_A_FULL + "\n\n" + _B)) == ""


@pytest.mark.parametrize("text", ["otra cosa", "1. Una", ""], ids=["diverge", "prefix", "empty"])
def test_complete_that_does_not_extend_emits_nothing(text):
    t = ChatTextTracker()
    t.feed(_delta("1. Una bomba de", "1. Una bomba de"))
    assert t.complete(text) == ""
    assert t.feed({"state": "delta", "deltaText": " calor"}) == " calor"


def test_complete_before_any_text_emits_nothing():
    assert ChatTextTracker().complete("Hola") == ""


def test_new_message_before_any_text_changes_nothing():
    t = ChatTextTracker()
    t.new_message()
    assert t.feed(_final("Hola")) == "Hola"


def test_new_message_whose_text_continues_everything_is_not_separated():
    t = ChatTextTracker()
    t.feed(_delta("Hola", "Hola"))
    t.new_message()
    assert t.feed(_delta(" mundo", "Hola mundo")) == " mundo"
    assert t.feed(_final("Hola mundo")) == ""


def test_tool_run_final_with_only_last_message():
    """Un run con herramienta: dos mensajes de asistente y un `final` con solo el último."""
    t = ChatTextTracker()
    out = [t.feed(_delta("Miro.", "Miro.")), t.feed(_delta("Hecho", "Hecho")), t.feed(_final("Hecho."))]
    assert out == ["Miro.", "\n\nHecho", "."]


def test_multi_message_final_that_matches_nothing_is_not_reemitted(caplog):
    caplog.set_level(logging.DEBUG)
    t = ChatTextTracker()
    t.feed(_delta("SECRETO uno", "SECRETO uno"))
    t.feed(_delta("SECRETO dos", "SECRETO dos"))
    assert t.feed(_final("SECRETO tres")) == ""
    assert "SECRETO" not in caplog.text


def test_growing_snapshot_scans_only_its_new_tail_for_surrogates(monkeypatch):
    """#376: a snapshot that extends `current` is not rescanned in full on every frame."""
    from fogar_gateway.services.openclaw import chat_text

    scanned = []
    real = chat_text._SURROGATE

    class Spy:
        def search(self, text):
            scanned.append(len(text))
            return real.search(text)

    monkeypatch.setattr(chat_text, "_SURROGATE", Spy())
    t = ChatTextTracker()
    text = "a" * 10_000
    assert t.feed(_delta("", message=text)) == text
    scanned.clear()
    assert t.feed(_delta("", message=text + "bc")) == "bc"
    assert scanned == [2]
    # A half emoji in the new tail is still found; the one in the prefix is remembered.
    assert t.feed(_delta("", message=text + "bc\ud83d")) == ""
    assert t.feed(_delta("", message=text + "bc\U0001f600")) == "\U0001f600"


# -- lines that hand over a file (`delivery.py`) -------------------------------------------


def _reply(name):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/openclaw_reply_files.json").read_text())
    return [f["payload"] for f in fixture[name]["frames"] if f["event"] == "chat"]


@pytest.mark.parametrize("name, text", [
    ("claude_cli_two_files", "Dos."), ("reply_with_image_and_document", "Los dos."), ("file_only_reply", ""),
    ("file_before_a_tool_call", "Te la dejo.\n\nListo."), ("background_run_never_delivered", "Ya está."),
])
def test_a_real_reply_with_files_never_shows_the_line(name, text):
    t = ChatTextTracker()
    out = [t.feed(p) for p in _reply(name)]
    assert "".join(out).rstrip() == text


@pytest.mark.parametrize("snapshots", [True, False])
@pytest.mark.parametrize("line", ["MEDIA:/srv/a/x.png", "[x](file:///srv/a/x.png)", '- MEDIA:"/srv/a b/x.png"'])
def test_the_line_cut_anywhere_never_shows(line, snapshots):
    """`claude-cli`: the first delta brings a snapshot and the rest only what they add."""
    text = f"Toma.\n{line}\nY esto\n{line}"
    for cut in range(1, len(text)):
        t = ChatTextTracker()
        out = t.feed(_delta(text[:cut], text[:cut]))
        for end in range(cut, len(text), 3):
            piece = text[end:end + 3]
            out += t.feed(_delta(piece, text[:end + 3] if snapshots else None))
            assert "/srv" not in out and "MEDIA" not in out and "file:" not in out
        assert (out + t.feed(_final(text))) == "Toma.\nY esto\n"


def test_a_last_line_that_could_have_been_one_comes_with_the_final():
    for final in (_final("Son\nMed"), {"state": "final"}):
        t = ChatTextTracker()
        assert t.feed(_delta("Son\nMed", "Son\nMed")) == "Son\n"
        assert t.feed(final) == "Med"


@pytest.mark.parametrize("first, shown", [("Son\nMed", "Son\n"), ("Med", "")])
def test_what_waited_is_not_lost_when_another_message_starts(first, shown):
    t = ChatTextTracker()
    assert t.feed(_delta(first, first)) == shown
    t.new_message()
    assert t.feed(_delta("Otra", "Otra")) == "Med\n\nOtra"
    assert t.feed(_final(f"{first}\n\nOtra")) == ""
    t.feed(_delta(first, first))
    t.new_message()
    assert t.feed({"state": "final"}) == "Med"


def test_complete_leaves_the_line_out():
    t = ChatTextTracker()
    assert t.feed(_delta("Voy", "Voy")) == "Voy"
    assert t.complete("Voy allá.\nMEDIA:/srv/a/x.png") == " allá.\n"


# -- two messages in a run, when nothing of the second can be shown yet ---------------------


@pytest.mark.parametrize("feed, text", [
    # A photo of the second: what it says so far could be a line that hands over a file.
    ([_delta("Voy a mirarlo.", "Voy a mirarlo."), _delta("Me", "Me"), _delta(" parece bien."),
      _final("Voy a mirarlo.\n\nMe parece bien.")], "Voy a mirarlo.\n\nMe parece bien."),
    ([_delta("Voy.", "Voy."), _delta("M", "M"), _final("Mañana llueve.")], "Voy.\n\nMañana llueve."),
    ([_delta("Voy.", "Voy."), None, _delta("M"), _final("Mañana llueve.")], "Voy.\n\nMañana llueve."),
    ([_delta("Voy.", "Voy."), None, _delta("M"), _final("Voy.\n\nMañana llueve.")], "Voy.\n\nMañana llueve."),
    ([_delta("Voy.", "Voy."), None, _delta("M"), {"state": "final"}], "Voy.\n\nM"),
    # It is also how the first starts: only what comes next tells.
    ([_delta("Mira.", "Mira."), _delta("M", "M"), _delta("añana.", "Mañana."), _final("Mañana.")], "Mira.\n\nMañana."),
    ([_delta("Mira.", "Mira."), _delta("M", "M"), _delta("Mira. Ya.", "Mira. Ya.")], "Mira. Ya."),
    # Nothing of the first could be shown either.
    ([_delta("Med", "Med"), _delta("Otra", "Otra"), _final("Med\n\nOtra")], "Med\n\nOtra"),
    ([_delta("Voy.", "Voy."), None, _delta("M"), None, _delta("Otra"), _final("Otra")], "Voy.\n\nM\n\nOtra"),
    ([_delta("Voy.", "Voy."), _delta("M", "M"), None, _delta("Otra"), _final("Otra")], "Voy.\n\nM\n\nOtra"),
    ([_delta("Voy.", "Voy."), None, _final("Otra cosa")], "Voy."),  # of no message seen: not said again
])
def test_a_second_message_comes_apart_and_once(feed, text):
    t = ChatTextTracker()
    out = ""
    for payload in feed:
        if payload is None:
            t.new_message()
        else:
            out += t.feed(payload)
    assert out == text


def test_messages_of_a_run_however_they_arrive():
    """Several messages that start like a delivery line, cut anywhere, as OpenClaw sends them (photos of each
    message, only what is new, each followed by the mark of another one, or before a tool: its end missing and
    the text emptied, which may not come): all of them, apart, once."""
    pick = random.Random(7)
    starts = ["M", "Me", "Mañana llueve", "**Listo**", "- uno\n- dos", "[x] hecho", "`a`", "1. a", "Voy", "MEDIA", "> cita"]
    for _ in range(3000):
        texts = [pick.choice(starts) + pick.choice(["", ".", " y ya", "\nMás.", "\n", "\nMEDIA:/srv/a/x.png"]) + f" {i}" * pick.randint(0, 1)
                 for i in range(pick.randint(2, 4))]
        clean = [split_delivery(text)[0] for text in texts]
        if any(b.startswith(a) or a.startswith(b) for i, a in enumerate(clean) for b in clean[i + 1:]):
            continue  # that is the same message, longer or cut
        photos, marked, tools = pick.choice([(True, False, False), (True, True, False), (False, True, False), (False, False, True)])
        t, out = ChatTextTracker(), ""
        for i, text in enumerate(texts):
            if marked and i:
                t.new_message()
            untold = tools and pick.random() < 0.3  # no `session.message` of it: its deltas are all there is
            at, end = 0, pick.randint(1, len(text)) if tools and not untold else len(text)
            called = tools and i + 1 < len(texts)  # the channel says so at its start and at its result
            while at < end:
                to = at + pick.randint(1, 6)
                if called and at and to >= end and pick.random() < 0.3:
                    t.tool_called()  # the last letters come behind the tool
                first = tools and i and not at
                out += t.feed(_delta(text[at:to], text[:to] if photos or first else None, replace=bool(first)))
                at = to
            if tools:
                steps = [partial(t.saw_whole, text)] * (not untold) + [t.tool_called] * 2 * called
                pick.shuffle(steps)
                for step in steps:
                    step()
                out += t.feed(_delta("", "", replace=True)) if pick.random() < 0.7 else ""
                if called and pick.random() < 0.5:
                    t.tool_called()  # its result, behind the emptied text
        out += t.feed(_final(pick.choice(["\n\n".join(texts), texts[-1]])))
        whole = clean[0]
        for before, text in zip(texts, clean[1:], strict=False):
            whole += ("\n" if "MEDIA:/" in before else "\n\n") + text
        assert out == whole, (texts, photos, marked, tools)
        assert "srv" not in out


@pytest.mark.parametrize("second", ["Mañana llueve.", "**Listo**, ya está.", "- uno\n- dos", "Voy yo.", "Otra cosa."])
@pytest.mark.parametrize("cut", [1, 2, 30])
@pytest.mark.parametrize("whole", [True, False])
def test_a_message_before_a_tool_comes_whole_and_apart(second, cut, whole):
    """2026.12.22, live: a message that ends fast leaves its last letters out of its deltas (they are in its
    `session.message`), the tool empties the text with a `replace`, and the next message starts with another."""
    t = ChatTextTracker()
    out = t.feed(_delta("Voy a mirarl", "Voy a mirarl"))
    if whole:
        t.saw_whole("Voy a mirarlo.")
    out += t.feed(_delta("", "", replace=True))
    out += t.feed(_delta(second[:cut], second[:cut], replace=True))
    for letter in second[cut:]:
        out += t.feed(_delta(letter))
    out += t.feed(_delta("", "", replace=True))
    out += t.feed(_final(f"Voy a mirarlo.\n\n{second}"))
    assert out == ("Voy a mirarlo." if whole else "Voy a mirarl") + f"\n\n{second}"


@pytest.mark.parametrize("second", ["M", "Mañan", "**", "Voy"])
def test_the_emptied_text_may_not_come(second):
    """With the connection busy OpenClaw joins it to the `replace` of the next message."""
    t = ChatTextTracker()
    out = t.feed(_delta("Voy a mirarl", "Voy a mirarl"))
    t.saw_whole("Voy a mirarlo.")
    out += t.feed(_delta(second, second, replace=True)) + t.feed(_delta(" y ya."))
    assert out + t.feed(_final(f"Voy a mirarlo.\n\n{second} y ya.")) == f"Voy a mirarlo.\n\n{second} y ya."


@pytest.mark.parametrize("last", ["```", "---"])
@pytest.mark.parametrize("first, apart", [
    ("Uno.\n", "Uno.\n\n\n"), ("Uno.\nMEDIA:/srv/a/x.png", "Uno.\n\n"), ("Uno.\nMEDIA:/srv/a/x.png\n", "Uno.\n\n\n"),
])
def test_a_last_line_of_marks_is_not_lost_behind_another_message(first, apart, last):
    t = ChatTextTracker()
    out = t.feed(_delta(first, first))
    t.new_message()
    out += t.feed(_delta(f"Dos.\n{last}"))
    assert out + t.feed(_final(f"{first}\n\nDos.\n{last}")) == f"{apart}Dos.\n{last}"


LONG = "".join(f"Frase {i}. " for i in range(900))[:8060]


@pytest.mark.parametrize("live, stored, final", [
    ("Aquí tienes. ", "Aquí tienes. [[audio_as_voice]]", "Aquí tienes. "),
    ("Vale.", "Vale.[[tts:text]]hola[[/tts:text]]", "Vale."),
    ("Hola. ", "Hola. [[reply_to_current]]", "Hola. "),
    (LONG[:7980], LONG[:8000] + "\n...(truncated)...", LONG),
], ids=["audio_as_voice", "tts", "reply_to_current", "display-cap"])
def test_what_only_the_stored_message_has_is_not_said(live, stored, final):
    """`session.message` keeps OpenClaw's own tags and is cut at 8,000 characters; the `chat` frames are not."""
    t = ChatTextTracker()
    out = t.feed(_delta(live, live))
    t.saw_whole(stored)
    out += t.feed(_delta("", "", replace=True))
    assert out + t.feed(_final(final)) == final


def test_after_a_tool_a_message_that_starts_like_the_one_before_is_another():
    t = ChatTextTracker()
    out = t.feed(_delta("Voy", "Voy"))
    t.saw_whole("Voy a mirarlo.")
    t.tool_called()
    out += t.feed(_delta("Voy a", "Voy a", replace=True)) + t.feed(_delta(" salir."))
    assert out + t.feed(_final("Voy a mirarlo.\n\nVoy a salir.")) == "Voy a mirarlo.\n\nVoy a salir."


def test_a_rewrite_of_the_whole_message_is_not_another():
    t = ChatTextTracker()
    out = t.feed(_delta("Voy a mirarl", "Voy a mirarl"))
    t.saw_whole("Voy a mirarlo.")
    out += t.feed(_delta("Voy a mirarlo.", "Voy a mirarlo.", replace=True))
    assert out + t.feed(_final("Voy a mirarlo.")) == "Voy a mirarlo."


@pytest.mark.parametrize("said, final", [
    ("Voy a mirarlo.\n\nMañana llueve.", "Mañana llueve."), ("Voy.\n\nUno.\n\nMañana llu", "Uno.\n\nMañana llueve."),
    ("Voy.\n\nM", "Mañana llueve."), ("Voy.\n\nToma.\nMEDIA:/srv/a/x.pdf", "Toma.\nMEDIA:/srv/a/x.pdf"),
])
def test_a_final_of_only_the_last_message_repeats_nothing(said, final):
    """`claude-cli` joins its messages in the deltas and ends with the last one (2026.12.22, live)."""
    t = ChatTextTracker()
    out = t.feed(_delta(said[:3], said[:3]))
    t.tool_called()
    out += t.feed(_delta(said[3:])) + t.feed(_delta("", "", replace=True)) + t.feed(_final(final))
    assert out == said.partition("\n\n")[0] + "\n\n" + split_delivery(final)[0]


def test_after_a_tool_a_replace_is_another_message():
    """`claude-cli` with the `message` tool: no emptied text and no message of its own before it."""
    t = ChatTextTracker()
    out = t.feed(_delta("Voy a mirarl", "Voy a mirarl"))
    t.tool_called()
    out += t.feed(_delta("o.")) + t.feed(_delta("Aquí va.", "Aquí va.", replace=True))
    assert out + t.feed(_final("Aquí va.")) == "Voy a mirarlo.\n\nAquí va."


def test_a_late_delta_after_the_whole_message_repeats_nothing():
    t = ChatTextTracker()
    out = t.feed(_delta("Voy a mirarl", "Voy a mirarl"))
    t.saw_whole("Voy a mirarlo.")
    out += t.feed(_delta("o.")) + t.feed(_delta("", "", replace=True)) + t.feed(_delta("Ya.", "Ya.", replace=True))
    t.saw_whole("Otro texto")  # not the message under way
    assert out + t.feed(_final("Voy a mirarlo.\n\nYa.")) == "Voy a mirarlo.\n\nYa."


def test_an_answer_rewritten_after_being_emptied_is_not_lost():
    t = ChatTextTracker()
    assert t.feed(_delta("Hola", "Hola")) + t.feed(_delta("", "", replace=True)) == "Hola"
    assert t.feed(_final("Adiós")) == "Adiós"


def test_a_message_in_blocks_never_shows_the_line():
    def message(*texts):
        return {"content": [{"type": "text", "text": x} if x else {"type": "toolCall"} for x in texts]}

    line = "MEDIA:/srv/a/x.pdf"
    for blocks, text in ((("Te lo paso.", "", line), "Te lo paso.\n"), ((line, "", "Listo."), "Listo."), (("una ", "sola"), "una sola")):
        assert ChatTextTracker().feed({"state": "final", "message": message(*blocks)}) == text


def test_many_small_deltas_stay_cheap():
    for text in ("a" * 40_000, "MEDIA:/" + "a" * 40_000, "[" + "a" * 40_000, "Una línea.\n" * 4_000):
        t = ChatTextTracker()
        start = time.process_time()
        for at in range(0, len(text), 4):
            t.feed(_delta(text[at:at + 4]))
        assert time.process_time() - start < 2
