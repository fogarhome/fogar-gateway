"""Per-person and per-household vocabulary (G1): `services/vocabulary.py`."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.db import database
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    HomeRecord,
    UserRecord,
    VocabularyReplacementRecord,
    VocabularyTermRecord,
)
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services.speech.ports import Replacement

HOME = DEFAULT_HOME_ID
ANA, BEA = "ana", "bea"
NBSP, ZWSP, RLO, LRI, RLM, BOM, LINE_SEP = (
    chr(c) for c in (0xA0, 0x200B, 0x202E, 0x2066, 0x200F, 0xFEFF, 0x2028)
)


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    eng = create_engine(
        f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False},
        hide_parameters=True,  # as get_engine()
    )
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(database, "_engine", eng)
    with Session(eng) as s:
        for uid in (ANA, BEA):
            s.add(UserRecord(id=uid, username=uid, display_name=uid, password_hash="x"))
        s.commit()
    yield eng
    eng.dispose()


# --- validation ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        ("  Fogar  ", 40, "Fogar"),
        ("ñandú", 40, "ñandú"),
        ("a" * 40, 40, "a" * 40),
        ("ñ" * 20, 40, "ñ" * 20),  # 40 bytes: counted in bytes, not characters
    ],
)
def test_clean_accepts_and_trims(text, limit, expected):
    assert vocab.clean(text, limit) == expected


def test_clean_normalizes_to_nfc_before_counting_bytes():
    nfd = "café"  # `e` + combining acute
    assert vocab.clean(nfd, 40) == "café"
    assert vocab.clean("ñ" * 20, 40) == "ñ" * 20  # 60 bytes decomposed, 40 composed


def test_a_decomposed_term_collides_with_its_composed_twin(engine):
    first, created = vocab.add_term(HOME, ANA, vocab.clean("café", 40))
    again, created_again = vocab.add_term(HOME, ANA, vocab.clean("café", 40))
    assert created and not created_again and again["id"] == first["id"]
    assert [t["term"] for t in vocab.list_terms(HOME, ANA)] == ["café"]
    vocab.add_rule(HOME, ANA, vocab.clean("café", 60), "x")
    _, rule_created = vocab.add_rule(HOME, ANA, vocab.clean("café", 60), "x")
    assert not rule_created


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "empty"), ("   ", "empty"), (NBSP, "empty"),
        ("a" * 41, "length"), ("ñ" * 21, "length"),  # 42 bytes
        ("a\x00b", "chars"), ("a\nb", "chars"), ("a\tb", "chars"), ("a\x7fb", "chars"),
        (f"a{ZWSP}b", "chars"),  # zero-width space
        (f"a{RLO}b", "chars"), (f"a{LRI}b", "chars"), (f"a{RLM}b", "chars"),  # bidi
        (f"a{BOM}b", "chars"), (f"a{LINE_SEP}b", "chars"),
        (None, "type"), (5, "type"),
    ],
)
def test_clean_rejects_without_echoing_the_text(text, error):
    with pytest.raises(vocab.InvalidText) as e:
        vocab.clean(text, 40)
    assert e.value.error == error
    if isinstance(text, str) and text.strip():
        assert text not in str(e.value) and text not in repr(e.value)


# --- terms: duplicates, ownership ---------------------------------------------------------------


def test_add_list_delete_a_term_per_owner(engine):
    view, created = vocab.add_term(HOME, ANA, "Fogar")
    assert created and view["term"] == "Fogar" and view["source"] == "manual" and view["hits"] == 0
    vocab.add_term(HOME, BEA, "Otra")
    vocab.add_term(HOME, None, "Casa")
    assert [t["term"] for t in vocab.list_terms(HOME, ANA)] == ["Fogar"]
    assert [t["term"] for t in vocab.list_terms(HOME, None)] == ["Casa"]
    # Another person's id, or the household's, is simply not found.
    assert vocab.delete_term(HOME, BEA, view["id"]) is False
    assert vocab.delete_term(HOME, None, view["id"]) is False
    assert vocab.delete_term(HOME, ANA, view["id"]) is True
    assert vocab.delete_term(HOME, ANA, view["id"]) is False
    assert vocab.list_terms(HOME, ANA) == []


def test_a_duplicate_term_is_judged_case_insensitively_per_owner(engine):
    first, _ = vocab.add_term(HOME, ANA, "Ñandú")
    again, created = vocab.add_term(HOME, ANA, "ñANDÚ")  # non-ASCII fold: SQLite lower() would miss it
    assert not created and again["id"] == first["id"] and again["term"] == "Ñandú"
    _, created = vocab.add_term(HOME, BEA, "ñandú")  # another person: its own
    assert created
    vocab.add_term(HOME, None, "Hogar")
    _, created = vocab.add_term(HOME, None, "hogar")  # the household's NULL owner collides too
    assert not created


def test_a_manual_add_promotes_a_learned_term(engine):
    learned, _ = vocab.add_term(HOME, ANA, "main", source="learned")
    assert learned["source"] == "learned"
    again, created = vocab.add_term(HOME, ANA, "Main")
    assert not created and again["id"] == learned["id"] and again["source"] == "manual"
    vocab.add_term(HOME, ANA, "main", source="learned")  # learning it again never demotes it
    assert vocab.list_terms(HOME, ANA)[0]["source"] == "manual"


# --- caps (C-G6) --------------------------------------------------------------------------------


def _fill_terms(engine, owner, n, source="manual", hits=0):
    with Session(engine) as s:
        for i in range(n):
            s.add(VocabularyTermRecord(
                home_id=HOME, user_id=owner, term=f"{source}{i}", term_key=f"{source}{i}",
                source=source, hits=hits + i,
            ))
        s.commit()


def test_a_learned_term_over_the_cap_forgets_the_least_used_learned_one(engine):
    _fill_terms(engine, ANA, 150)  # manual
    _fill_terms(engine, ANA, 50, source="learned", hits=1)  # learned0 has the fewest hits
    _, created = vocab.add_term(HOME, ANA, "nuevo", source="learned")
    assert created
    names = {t["term"] for t in vocab.list_terms(HOME, ANA)}
    assert len(names) == vocab.MAX_PER_OWNER
    assert "nuevo" in names and "learned0" not in names and "learned1" in names
    assert all(f"manual{i}" in names for i in range(150))  # never a manual one


def test_the_least_used_is_by_hits_then_last_use_then_age(engine):
    now = datetime.now(UTC)
    with Session(engine) as s:
        for i in range(vocab.MAX_PER_OWNER):
            s.add(VocabularyTermRecord(
                home_id=HOME, user_id=ANA, term=f"t{i}", term_key=f"t{i}", source="learned",
                hits=5, last_used_at=now - timedelta(days=i),
            ))
        s.commit()
    vocab.add_term(HOME, ANA, "nuevo", source="learned")
    names = {t["term"] for t in vocab.list_terms(HOME, ANA)}
    assert "t199" not in names and "t0" in names  # same hits: the oldest use goes


def test_a_manual_term_at_the_cap_forgets_the_least_used_learned_one(engine):
    """What the person types is never refused while something learned can make room."""
    _fill_terms(engine, ANA, 150)
    _fill_terms(engine, ANA, 50, source="learned", hits=1)
    view, created = vocab.add_term(HOME, ANA, "escrito")
    assert created and view["source"] == "manual"
    names = {t["term"] for t in vocab.list_terms(HOME, ANA)}
    assert len(names) == vocab.MAX_PER_OWNER
    assert "escrito" in names and "learned0" not in names and "learned1" in names
    assert all(f"manual{i}" in names for i in range(150))


def test_a_manual_term_over_a_cap_of_manual_ones_is_refused_and_so_is_a_learned_one(engine):
    _fill_terms(engine, ANA, vocab.MAX_PER_OWNER)
    with pytest.raises(vocab.VocabularyFull):  # every row is manual: nothing may be forgotten
        vocab.add_term(HOME, ANA, "otro")
    with pytest.raises(vocab.VocabularyFull):  # and a learned one is refused, as before
        vocab.add_term(HOME, ANA, "otro", source="learned")
    assert len(vocab.list_terms(HOME, ANA)) == vocab.MAX_PER_OWNER
    vocab.add_term(HOME, BEA, "otro")  # the cap is per owner
    vocab.add_term(HOME, None, "otro")


def test_rule_caps_follow_the_same_rule(engine):
    with Session(engine) as s:
        for i in range(vocab.MAX_PER_OWNER):
            s.add(VocabularyReplacementRecord(
                home_id=HOME, user_id=ANA, from_text=f"f{i}", from_key=f"f{i}", to_text="x",
                source="learned" if i < 10 else "manual",
            ))
        s.commit()
    _, created = vocab.add_rule(HOME, ANA, "nueva", "y", source="learned")
    assert created
    kept = {r["from"] for r in vocab.list_rules(HOME, ANA)}
    assert "f0" not in kept and "nueva" in kept and len(kept) == vocab.MAX_PER_OWNER
    vocab.add_rule(HOME, ANA, "otra", "y")  # manual: forgets the next learned one (f1)
    kept = {r["from"] for r in vocab.list_rules(HOME, ANA)}
    assert "otra" in kept and "f1" not in kept and len(kept) == vocab.MAX_PER_OWNER
    for i in range(2, 10):  # the learned ones left make room, one each
        vocab.add_rule(HOME, ANA, f"m{i}", "y")
    vocab.add_rule(HOME, ANA, "ultima", "y")  # `nueva`, the last learned one, goes
    with pytest.raises(vocab.VocabularyFull):
        vocab.add_rule(HOME, ANA, "sin-sitio", "y")  # now every row is manual


# --- rules ----------------------------------------------------------------------------------------


def test_rules_dedupe_by_from_and_a_different_to_is_a_conflict(engine):
    view, created = vocab.add_rule(HOME, ANA, "Mine", "main")
    assert created and view["from"] == "Mine" and view["to"] == "main"
    again, created = vocab.add_rule(HOME, ANA, "mine", "main")
    assert not created and again["id"] == view["id"]
    with pytest.raises(vocab.RuleExists):
        vocab.add_rule(HOME, ANA, "MINE", "otra")
    assert vocab.add_rule(HOME, BEA, "mine", "otra")[1]
    assert vocab.delete_rule(HOME, BEA, view["id"]) is False
    assert vocab.delete_rule(HOME, ANA, view["id"]) is True


# --- what a device sends ----------------------------------------------------------------------------


def test_lists_for_a_personal_device_has_the_person_and_the_household_but_never_others(engine):
    vocab.add_term(HOME, ANA, "AnaTerm")
    vocab.add_term(HOME, BEA, "BeaTerm")
    vocab.add_term(HOME, None, "CasaTerm")
    vocab.add_rule(HOME, ANA, "a", "A")
    vocab.add_rule(HOME, BEA, "b", "B")
    vocab.add_rule(HOME, None, "c", "C")
    terms, rules, _ = vocab.lists_for(HOME, ANA)
    assert terms == ("AnaTerm", "CasaTerm")  # personal before household
    assert [(r.from_text, r.to_text) for r in rules] == [("a", "A"), ("c", "C")]
    # A household device (no person): only the household's.
    terms, rules, _ = vocab.lists_for(HOME, None)
    assert terms == ("CasaTerm",) and [r.from_text for r in rules] == ["c"]


def test_terms_are_ordered_manual_first_then_by_use(engine):
    with Session(engine) as s:
        def add(term, owner, source, hits=0, used=None):
            s.add(VocabularyTermRecord(
                home_id=HOME, user_id=owner, term=term, term_key=term.casefold(), source=source,
                hits=hits, last_used_at=used,
            ))
        now = datetime.now(UTC)
        add("learned-hot", ANA, "learned", hits=9)
        add("learned-cold", ANA, "learned", hits=1)
        add("learned-recent", ANA, "learned", hits=1, used=now)
        add("manual-house", None, "manual")
        add("manual-mine", ANA, "manual")
        add("learned-house-hot", None, "learned", hits=50)
        s.commit()
    terms, *_ = vocab.lists_for(HOME, ANA)
    assert terms == (  # a tie goes to the person: manual-mine before manual-house
        "manual-mine", "manual-house", "learned-house-hot", "learned-hot", "learned-recent",
        "learned-cold",
    )


def test_a_tie_goes_to_the_newest_so_a_fresh_manual_term_is_sent_first(engine):
    for term in ("old1", "old2", "fresh"):
        vocab.add_term(HOME, ANA, term)
    for from_ in ("r1", "r2", "r3"):
        vocab.add_rule(HOME, ANA, from_, "x")
    terms, rules, _ = vocab.lists_for(HOME, ANA)
    assert terms == ("fresh", "old2", "old1")
    assert [r.from_text for r in rules] == ["r3", "r2", "r1"]


def test_the_person_wins_a_duplicate_term_and_rule(engine):
    vocab.add_term(HOME, None, "Main", source="manual")
    vocab.add_term(HOME, ANA, "main", source="learned")
    vocab.add_rule(HOME, None, "Mine", "casa")
    vocab.add_rule(HOME, ANA, "mine", "main")
    terms, rules, _ = vocab.lists_for(HOME, ANA)
    assert terms == ("main",)  # the person's spelling, though the household's is manual
    assert [(r.from_text, r.to_text) for r in rules] == [("mine", "main")]
    assert vocab.lists_for(HOME, None)[0] == ("Main",)


def test_a_term_in_both_lists_ranks_by_its_best_source_and_is_spelled_as_the_person_has_it(engine):
    vocab.add_term(HOME, None, "Alfa", source="manual")  # the household typed it
    vocab.add_term(HOME, ANA, "alfa", source="learned")  # the person's learned copy, no hits
    vocab.add_term(HOME, ANA, "hot", source="learned")
    with Session(engine) as s:
        s.exec(update(VocabularyTermRecord).where(VocabularyTermRecord.term == "hot").values(hits=9))
        s.commit()
    terms, *_ = vocab.lists_for(HOME, ANA)
    assert terms == ("alfa", "hot")  # manual somewhere beats the hot learned one; no duplicate


def test_the_lists_are_capped_and_rule_ids_are_r_plus_the_row_id(engine):
    _fill_terms(engine, ANA, 150)
    _fill_terms(engine, None, 100, source="learned")
    with Session(engine) as s:
        for i in range(vocab.MAX_PER_OWNER):
            s.add(VocabularyReplacementRecord(
                home_id=HOME, user_id=ANA, from_text=f"p{i}", from_key=f"p{i}", to_text="x",
                source="manual",
            ))
            s.add(VocabularyReplacementRecord(
                home_id=HOME, user_id=None, from_text=f"h{i}", from_key=f"h{i}", to_text="y",
                source="manual",
            ))
        s.commit()
    terms, rules, _ = vocab.lists_for(HOME, ANA)
    assert len(terms) == vocab.MAX_TERMS_SENT == 100
    assert len(rules) == vocab.MAX_RULES_SENT == 200
    assert all(r.from_text.startswith("p") for r in rules)  # personal first, so they fill it
    with Session(engine) as s:
        newest = s.exec(select(VocabularyReplacementRecord).where(
            VocabularyReplacementRecord.from_text == "p199")).one()
    assert rules[0] == Replacement(f"r{newest.id}", "p199", "x")  # newest first


# --- usage ------------------------------------------------------------------------------------------


def test_mark_rules_used_bumps_only_known_ids_of_the_home(engine):
    view, _ = vocab.add_rule(HOME, ANA, "mine", "main")
    other, _ = vocab.add_rule(HOME, BEA, "x", "y")
    vocab.mark_rules_used(HOME, [f"r{view['id']}", "nonsense", "r", "r99999", "r-1", "x1"])
    rows = {r["id"]: r["last_used_at"] for r in vocab.list_rules(HOME, ANA) + vocab.list_rules(HOME, BEA)}
    assert rows[view["id"]] is not None and rows[other["id"]] is None
    vocab.mark_rules_used("another-home", [f"r{other['id']}"])
    assert vocab.list_rules(HOME, BEA)[0]["last_used_at"] is None


def test_the_lists_keep_the_row_ids_of_the_terms_in_the_order_sent(engine):
    mine = vocab.add_term(HOME, ANA, "mine", "learned")[0]
    house = vocab.add_term(HOME, None, "house")[0]
    both_house = vocab.add_term(HOME, None, "Both")[0]
    both_mine = vocab.add_term(HOME, ANA, "both", "learned")[0]
    vocab.add_term(HOME, BEA, "theirs")
    lists = vocab.lists_for(HOME, ANA)
    assert lists.vocabulary == ("both", "house", "mine")  # manual first, then the learned ones
    # The id is the row that was spelled out: the person's copy of a term in both lists.
    assert lists.term_ids == (both_mine["id"], house["id"], mine["id"])
    assert both_house["id"] not in lists.term_ids
    assert len(lists.term_ids) == len(lists.vocabulary)


def test_mark_terms_used_bumps_only_learned_terms_of_the_home_by_id(engine):
    learned = vocab.add_term(HOME, ANA, "learned", "learned")[0]
    manual = vocab.add_term(HOME, ANA, "manual")[0]
    other = vocab.add_term(HOME, BEA, "other", "learned")[0]
    vocab.mark_terms_used(HOME, [learned["id"], manual["id"], 99999])
    used = {t["id"]: t["last_used_at"] for t in vocab.list_terms(HOME, ANA)}
    assert used[learned["id"]] is not None and used[manual["id"]] is None  # manual never expires
    vocab.mark_terms_used("another-home", [other["id"]])
    vocab.mark_terms_used(HOME, [])
    assert vocab.list_terms(HOME, BEA)[0]["last_used_at"] is None


def test_mark_terms_used_never_raises(engine, monkeypatch, caplog):
    def boom():
        raise RuntimeError("SENTINEL-TEXT")

    monkeypatch.setattr(vocab, "get_engine", boom)
    vocab.mark_terms_used(HOME, [1])
    assert "SENTINEL-TEXT" not in caplog.text and "RuntimeError" in caplog.text


def test_mark_rules_used_never_raises(engine, monkeypatch, caplog):
    def boom():
        raise RuntimeError("SENTINEL-TEXT")

    monkeypatch.setattr(vocab, "get_engine", boom)
    vocab.mark_rules_used(HOME, ["r1"])
    assert "SENTINEL-TEXT" not in caplog.text and "RuntimeError" in caplog.text


# --- deleting the owner deletes the vocabulary (CASCADE) ------------------------------------------


def test_deleting_the_person_or_the_home_deletes_their_vocabulary(engine):
    vocab.add_term(HOME, ANA, "x")
    vocab.add_rule(HOME, ANA, "x", "y")
    vocab.add_term(HOME, BEA, "z")
    with Session(engine) as s:
        s.delete(s.get(UserRecord, ANA))
        s.commit()
    assert vocab.list_terms(HOME, ANA) == [] and vocab.list_rules(HOME, ANA) == []
    assert len(vocab.list_terms(HOME, BEA)) == 1
    vocab.add_term(HOME, None, "casa")
    with Session(engine) as s:
        s.delete(s.get(HomeRecord, HOME))
        s.commit()
        assert s.exec(select(VocabularyTermRecord)).all() == []
