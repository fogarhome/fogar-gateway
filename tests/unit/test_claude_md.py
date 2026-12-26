"""CLAUDE.md se carga en cada sesión y subagente: tope de tamaño y enlaces vivos."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 16_000


def test_claude_md_stays_small():
    size = (ROOT / "CLAUDE.md").stat().st_size
    assert size <= MAX_BYTES, f"CLAUDE.md: {size} bytes; el detalle va en docs/architecture/"


def test_claude_md_links_exist_and_cover_every_area():
    links = set(re.findall(r"\]\(([^)#:]+)\)", (ROOT / "CLAUDE.md").read_text(encoding="utf-8")))
    assert [link for link in links if not (ROOT / link).exists()] == []
    areas = {f"docs/architecture/{path.name}" for path in (ROOT / "docs/architecture").glob("*.md")}
    assert areas <= links
