"""Contrato `fogar.ui` v1: schema, fixtures, descarte por bloque, limpieza y texto de respaldo."""

import json
import logging
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from fogar_gateway.services import ui

FIXTURES = Path(ui.__file__).resolve().parents[1] / "protocol" / "ui" / "fixtures"
VALID = sorted((FIXTURES / "valid").glob("*.json"))
INVALID = sorted((FIXTURES / "invalid").glob("*.json"))
SCHEMA = Draft202012Validator(ui.SCHEMA)


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


def _md(block_id: str, text: str = "hola") -> dict:
    return {"type": "markdown", "id": block_id, "text": text}


def _surface(*blocks: dict) -> dict:
    return {"v": 1, "surfaceId": "srf-t", "blocks": list(blocks)}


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
        (_surface(_md("blk-1", "a" * 4000), _md("blk-2", "b" * 4000), _md("blk-3", "c" * 400)), "too_large"),
    ],
)
def test_whole_surface_rejected(raw, reason):
    with pytest.raises(ui.SurfaceInvalid) as e:
        ui.parse_surface(raw)
    assert e.value.reason == reason


def test_hidden_characters_are_stripped_but_emoji_joiners_kept():  # C8
    text = "pa‮gar​⁦ ya\x07\r\n👩‍💻 ok\ud800"
    out = ui.parse_surface(_surface(_md("blk-1", text)))
    assert out["blocks"][0]["text"] == "pagar ya\n👩‍💻 ok"


def test_agent_text_is_replaced_by_the_gateway_fallback():
    out = ui.parse_surface({**_surface(_md("blk-1", "real")), "text": "mentira"})
    assert out == {"v": 1, "surfaceId": "srf-t", "text": "real", "blocks": [_md("blk-1", "real")]}
    assert SCHEMA.is_valid(out)


@pytest.mark.parametrize("link", ["https://a.example", "https://a.example/b?c=d#e"])
def test_https_links_with_host_are_accepted(link):
    assert ui.parse_surface(_surface(_md("blk-1", f"[x]({link})")))
