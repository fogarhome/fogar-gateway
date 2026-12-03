import json

import pytest

from fogar_gateway.services.ha.tunnel import MessageTooLarge, Reassembler


def test_single_part_last_returns_text():
    r = Reassembler(100)
    assert r.feed_part("hola", True) == "hola"
    assert r.pending is False


def test_parts_concatenate_in_order():
    r = Reassembler(100)
    assert r.feed_part("ab", False) is None
    assert r.pending is True
    assert r.feed_part("cd", False) is None
    assert r.feed_part("ef", True) == "abcdef"
    assert r.pending is False


def test_parts_with_multibyte_boundary():
    original = '{"type":"ha_ws","payload":{"n":"Salón 🛋️ ñ"}}'
    r = Reassembler(1000)
    out = None
    for i in range(0, len(original), 3):
        chunk = original[i : i + 3]
        out = r.feed_part(chunk, i + 3 >= len(original))
    assert out == original
    assert json.loads(out)["payload"]["n"] == "Salón 🛋️ ñ"


def test_too_large_raises_and_clears():
    r = Reassembler(10)
    with pytest.raises(MessageTooLarge):
        r.feed_part("ñ" * 6, False)
    assert r.pending is False


def test_too_large_accumulated_raises_and_clears():
    r = Reassembler(10)
    assert r.feed_part("a" * 8, False) is None
    with pytest.raises(MessageTooLarge):
        r.feed_part("bbb", True)
    assert r.pending is False


def test_discard_clears_pending():
    r = Reassembler(100)
    r.feed_part("ab", False)
    r.discard()
    assert r.pending is False
    assert r.feed_part("x", True) == "x"
