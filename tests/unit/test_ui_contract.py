"""Contrato `fogar.ui` v1: schema, fixtures, descarte por bloque, limpieza y texto de respaldo."""

import json
import logging
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from fogar_gateway.services import ui

# Las fixtures no van en el wheel: se leen del repo, no del paquete instalado.
FIXTURES = (
    Path(__file__).resolve().parents[2] / "src" / "fogar_gateway" / "protocol" / "ui" / "fixtures"
)
VALID = sorted((FIXTURES / "valid").glob("*.json"))
INVALID = sorted((FIXTURES / "invalid").glob("*.json"))
SCHEMA = Draft202012Validator(ui.SCHEMA)


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


def _md(block_id: str, text: str = "hola") -> dict:
    return {"type": "markdown", "id": block_id, "text": text}


def _surface(*blocks: dict) -> dict:
    return {"v": 1, "surfaceId": "srf-t", "blocks": list(blocks)}


def _nested(depth: int) -> list:
    out: list = []
    for _ in range(depth):
        out = [out]
    return out


def _opts(block_id: str, *values: str) -> dict:
    return {
        "type": "options",
        "id": block_id,
        "prompt": "¿Cuál?",
        "options": [{"value": v, "label": f"L{i}"} for i, v in enumerate(values)],
    }


def test_schema_is_valid_draft_2020_12():
    Draft202012Validator.check_schema(ui.SCHEMA)
    assert VALID and INVALID


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_valid_fixture_passes_schema_and_keeps_every_block(path):  # C1
    raw = _load(path)
    assert not list(SCHEMA.iter_errors(raw))
    assert ui.parse_surface(raw)["blocks"] == raw["blocks"]


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_fixture_fails_schema_and_the_gateway(path):  # C1, C8
    raw = _load(path)
    assert not SCHEMA.is_valid(raw)
    with pytest.raises(ui.SurfaceInvalid):
        ui.parse_surface(raw)


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_fallback_matches_fixture_and_hides_ids_and_values(path):  # C3
    raw = _load(path)
    text = ui.parse_surface(raw)["text"]
    assert text == path.with_suffix(".txt").read_text()
    blocks = raw["blocks"] + [b["child"] for b in raw["blocks"] if "child" in b]
    hidden = [raw["surfaceId"], *(b["id"] for b in blocks)]
    hidden += [o["value"] for b in blocks for o in b.get("options", [])]
    assert not [h for h in hidden if h in text]


def test_invalid_block_is_dropped_and_the_rest_kept(caplog):  # C2
    bad = {"type": "markdown", "id": "blk-bad", "text": "[x](http://a.example)", "secret": "no-log"}
    with caplog.at_level(logging.WARNING, logger=ui.__name__):
        out = ui.parse_surface(_surface(_md("blk-1"), bad, _md("blk-3")))
    assert [b["id"] for b in out["blocks"]] == ["blk-1", "blk-3"]
    assert "bloque 1 descartado (invalid_block)" in caplog.text
    assert "no-log" not in caplog.text and "a.example" not in caplog.text


def test_repeated_id_drops_the_later_block_including_card_children():
    card = {"type": "card", "id": "blk-card", "title": "T", "child": _md("blk-1")}
    self_dup = {"type": "card", "id": "blk-x", "title": "T", "child": _md("blk-x")}
    out = ui.parse_surface(_surface(_md("blk-1"), card, self_dup, _md("blk-2")))
    assert [b["id"] for b in out["blocks"]] == ["blk-1", "blk-2"]


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ([], "not_object"),
        ({"v": 1, "surfaceId": "srf-t"}, "invalid_envelope"),
        ({**_surface(_md("blk-1")), "extra": 1}, "invalid_envelope"),
        (_surface(*[_md(f"blk-{i}") for i in range(21)]), "invalid_envelope"),
        (_surface({"type": "html", "id": "blk-1"}), "no_valid_blocks"),
        (
            _surface(_md("blk-1", "a" * 4000), _md("blk-2", "b" * 4000), _md("blk-3", "c" * 400)),
            "too_large",
        ),
        # se limpiaría a casi nada, pero no se llega a recorrer
        (_surface(_md("blk-1", "x" + "\U0000200b" * 70_000)), "too_large"),
        ({**_surface(_md("blk-1")), "extra": _nested(5000)}, "malformed"),
        ({**_surface(_md("blk-1")), "extra": object()}, "malformed"),
    ],
)
def test_whole_surface_rejected(raw, reason):
    with pytest.raises(ui.SurfaceInvalid) as e:
        ui.parse_surface(raw)
    assert e.value.reason == reason


HIDDEN = (
    "\x07\r\x85\x9b\xad\U0000034f\U0000061c\U0000115f\U0000180b\U0000200b\U0000200e\U00002028"
    "\U00002029\U0000202e\U00002060\U00002066\U0000206a\U00002800\U00003164\U0000feff\U0000ffa0\U0000fff9"
    "\U00013430\U0001bca0\U0001d173\U000e0041\U000e007f\U000e0100\U000e01ef\ud800"
)


@pytest.mark.parametrize("ch", HIDDEN, ids=lambda c: f"U+{ord(c):04X}")
def test_hidden_character_is_stripped(ch):  # C8
    assert ui.parse_surface(_surface(_md("blk-1", f"pa{ch}gar")))["blocks"][0]["text"] == "pagar"


def test_emoji_joiners_and_variation_selectors_are_kept():
    # ZWJ (emoji compuesto), VS16 (emoji) y ZWNJ (persa), más \n y \t
    text = "\U0001f469\U0000200d\U0001f4bb \U00002764\U0000fe0f \U00000645\U000006cc\U0000200c\U0000062e\n\tok"
    assert ui.parse_surface(_surface(_md("blk-1", text)))["blocks"][0]["text"] == text


@pytest.mark.parametrize("blank", [" ", "\t", "\U00002003", "\U00003000"])
def test_blank_labels_and_titles_are_rejected(blank):
    for block in (
        {"type": "approval", "id": "blk-1", "title": blank},
        {**_opts("blk-1", "a", "b"), "prompt": blank},
    ):
        with pytest.raises(ui.SurfaceInvalid):
            ui.parse_surface(_surface(block))
    opts = _opts("blk-1", "a", "b")
    opts["options"][0]["label"] = blank
    with pytest.raises(ui.SurfaceInvalid):
        ui.parse_surface(_surface(opts))


def test_repeated_option_value_drops_the_block_also_inside_a_card():
    card = {"type": "card", "id": "blk-card", "title": "T", "child": _opts("blk-in", "a", "a")}
    out = ui.parse_surface(_surface(_opts("blk-1", "a", "a"), card, _opts("blk-2", "a", "b")))
    assert [b["id"] for b in out["blocks"]] == ["blk-2"]


def test_agent_text_is_replaced_by_the_gateway_fallback():
    out = ui.parse_surface({**_surface(_md("blk-1", "real")), "text": "mentira"})
    assert out == {"v": 1, "surfaceId": "srf-t", "text": "real", "blocks": [_md("blk-1", "real")]}
    assert SCHEMA.is_valid(out)


@pytest.mark.parametrize(
    "link",
    [
        "https://a.example",
        "https://a.example/b?c=d#e",
        "https://a.example:8443/",
        "https://xn--pple-43d.com",
    ],
)
def test_https_links_with_host_are_accepted(link):
    assert ui.parse_surface(_surface(_md("blk-1", f"[x]({link}) y 3 < 5")))


@pytest.mark.parametrize(
    "text",
    [
        "[x][]",
        "[x]\n[x]: https://a.example",
        "> [r]: http://e.example\n\n[r]",
        "- [r]: http://e.example\n\n[r]",
        "[a\\]b]: http://e.example\n\n[a\\]b]",
        "<http://a.example>",
        "<br>",
        "![x](https://a.example/p.png)",
    ],
)
def test_markdown_constructs_outside_the_subset_are_rejected(text):  # C8
    with pytest.raises(ui.SurfaceInvalid):
        ui.parse_surface(_surface(_md("blk-1", text)))


def test_supported_blocks_reads_only_known_ui1_capabilities():
    caps = ["screen", "ui1-markdown", "ui1-options", "ui1-table", "ui2-card", "markdown"]
    assert ui.supported_blocks(caps) == {"markdown", "options"}
    assert ui.supported_blocks(None) == frozenset()


def test_client_missing_a_block_gets_the_text_not_the_block():  # C4
    surface = ui.parse_surface(_surface(_md("blk-1"), _opts("blk-2", "a", "b")))
    out = ui.for_client(surface, frozenset({"markdown"}))
    assert out == {**surface, "blocks": []}
    assert "L0" in out["text"] and "L1" in out["text"]


def test_card_child_counts_as_a_block_the_client_must_paint():  # C4
    card = {"type": "card", "id": "blk-1", "title": "T", "child": _opts("blk-2", "a", "b")}
    surface = ui.parse_surface(_surface(card))
    assert ui.for_client(surface, frozenset({"card"}))["blocks"] == []
    assert ui.for_client(surface, frozenset({"card", "options"})) is surface


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_client_painting_every_block_gets_the_surface_as_is(path):
    surface = ui.parse_surface(_load(path))
    assert ui.for_client(surface, ui.BLOCK_TYPES) is surface


def test_client_painting_no_block_gets_no_surface():
    assert ui.for_client(ui.parse_surface(_surface(_md("blk-1"))), frozenset()) is None
