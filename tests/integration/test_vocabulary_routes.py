# ruff: noqa: F811 — fixtures are imported from test_ha_control_api
"""`/me/vocabulary` and `/homes/{id}/vocabulary` (JGW 2026-12-15, G1): ownership (C-G5), the
household's admin routes, validation, caps and privacy (nothing of the texts in logs, errors or
`audit_events`, C-G13)."""

import json
import logging

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    AuditEventRecord,
    VocabularyReplacementRecord,
    VocabularyTermRecord,
)
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services.departures import _erase_person
from tests.integration.test_auth import _add_user
from tests.integration.test_ha_control_api import (  # noqa: F401 — fixtures
    _device,
    member,
    owner,
    tv,
)

# Unique strings that must never come back in a log, an error or an audit row.
TERM = "Zq7Termino"
FROM, TO = "Zq7Origen", "Zq7Destino"
HOME = "/homes/home/vocabulary"
ME = "/me/vocabulary"
ZWSP, RLO, LRI = (chr(c) for c in (0x200B, 0x202E, 0x2066))  # zero-width space, bidi override/isolate


@pytest.fixture(autouse=True)
def _fresh_write_budget():
    from fogar_gateway.api import vocabulary_routes

    vocabulary_routes._writes.clear()
    yield
    vocabulary_routes._writes.clear()


@pytest.fixture
def reader(db_engine):
    """A person with only `conversations:read`."""
    return _device(db_engine, "movil-lee", ["conversations:read"], _add_user(db_engine, "lee"))


@pytest.fixture
def reviewer(db_engine):
    """A member who can read the home (`home:read`) but is no admin."""
    scopes = ["conversations:read", "conversations:write", "home:read"]
    return _device(db_engine, "movil-rev", scopes, _add_user(db_engine, "rev"))


def _all_audit_text(db_engine) -> str:
    with Session(db_engine) as s:
        return json.dumps([r.model_dump(mode="json") for r in s.exec(select(AuditEventRecord)).all()])


# --- /me: the person's own ------------------------------------------------------------------------


def test_a_person_adds_lists_and_deletes_their_own_terms_and_rules(client, member):
    r = client.post(ME, json={"term": f"  {TERM}  "}, headers=member)
    assert r.status_code == 201, r.text
    term = r.json()
    assert term["term"] == TERM and term["source"] == "manual" and term["hits"] == 0
    again = client.post(ME, json={"term": TERM.lower()}, headers=member)
    assert again.status_code == 200 and again.json()["id"] == term["id"]  # same term, any case
    assert [t["id"] for t in client.get(ME, headers=member).json()] == [term["id"]]

    r = client.post(f"{ME}/replacements", json={"from": FROM, "to": TO}, headers=member)
    assert r.status_code == 201, r.text
    rule = r.json()
    assert (rule["from"], rule["to"], rule["source"]) == (FROM, TO, "manual")
    assert client.post(
        f"{ME}/replacements", json={"from": FROM.upper(), "to": TO}, headers=member
    ).status_code == 200
    r = client.post(f"{ME}/replacements", json={"from": FROM, "to": "otra"}, headers=member)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "rule_exists"}
    assert [x["id"] for x in client.get(f"{ME}/replacements", headers=member).json()] == [rule["id"]]

    assert client.delete(f"{ME}/replacements/{rule['id']}", headers=member).status_code == 204
    assert client.delete(f"{ME}/{term['id']}", headers=member).status_code == 204
    assert client.delete(f"{ME}/{term['id']}", headers=member).status_code == 404
    assert client.get(ME, headers=member).json() == []
    assert client.get(f"{ME}/replacements", headers=member).json() == []


def test_nobody_sees_or_deletes_another_persons_vocabulary(client, owner, member):
    """C-G5: another person's id is a 404, their lists never show it, and the household's
    is not reachable through `/me` either."""
    mine = client.post(ME, json={"term": "Mia"}, headers=member).json()
    rule = client.post(f"{ME}/replacements", json={"from": "a", "to": "b"}, headers=member).json()
    theirs = client.post(ME, json={"term": "Suya"}, headers=owner).json()
    their_rule = client.post(f"{ME}/replacements", json={"from": "c", "to": "d"}, headers=owner).json()
    household = client.post(f"{HOME}", json={"term": "Casa"}, headers=owner).json()

    assert [t["term"] for t in client.get(ME, headers=member).json()] == ["Mia"]
    assert [r["from"] for r in client.get(f"{ME}/replacements", headers=member).json()] == ["a"]
    for url in (f"{ME}/{theirs['id']}", f"{ME}/replacements/{their_rule['id']}",
                f"{ME}/{household['id']}"):
        assert client.delete(url, headers=member).status_code == 404, url
    assert client.delete(f"{ME}/{mine['id']}", headers=owner).status_code == 404
    assert client.delete(f"{ME}/replacements/{rule['id']}", headers=owner).status_code == 404
    # Nothing was deleted by those attempts.
    assert len(client.get(ME, headers=owner).json()) == 1
    assert len(client.get(ME, headers=member).json()) == 1


def test_a_household_device_or_the_machine_has_no_person(client, tv, admin_headers):
    calls = [
        ("GET", ME, None), ("POST", ME, {"term": "x"}), ("DELETE", f"{ME}/1", None),
        ("GET", f"{ME}/replacements", None), ("POST", f"{ME}/replacements", {"from": "a", "to": "b"}),
        ("DELETE", f"{ME}/replacements/1", None),
    ]
    for headers in (tv, admin_headers):
        for method, url, body in calls:
            r = client.request(method, url, headers=headers, **({"json": body} if body else {}))
            assert r.status_code == 403 and r.json()["detail"] == {"code": "person_required"}, (method, url)


def test_the_scope_of_the_channel_gates_reads_and_writes(client, member, reader):
    assert client.get(ME, headers=reader).status_code == 200
    r = client.post(ME, json={"term": "x"}, headers=reader)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert client.delete(f"{ME}/1", headers=reader).status_code == 403
    assert client.get(ME).status_code == 401  # no credential
    assert client.post(ME, json={"term": "x"}).status_code == 401


# --- validation -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {}, {"term": ""}, {"term": "   "}, {"term": "x" * 41}, {"term": "ñ" * 21},
        {"term": "a" + chr(0) + "b"}, {"term": f"a{ZWSP}b"}, {"term": f"a{RLO}b"}, {"term": "a" + chr(10) + "b"},
        {"term": 5}, {"term": None}, {"term": "ok", "extra": 1},
    ],
)
def test_a_bad_term_is_a_422_that_never_echoes_it(client, member, body, caplog):
    caplog.set_level(logging.DEBUG)
    r = client.post(ME, json=body, headers=member)
    assert r.status_code == 422, r.text
    for value in body.values():
        if isinstance(value, str) and len(value) > 3:
            assert value not in r.text
    assert client.get(ME, headers=member).json() == []


@pytest.mark.parametrize(
    "body",
    [
        {"from": "a"}, {"to": "b"}, {"from": "", "to": "b"}, {"from": "a", "to": ""},
        {"from": "x" * 61, "to": "b"}, {"from": "a", "to": "y" * 61}, {"from": "a\x07", "to": "b"},
        {"from": "a", "to": f"b{LRI}"}, {"from_": "a", "to": "b"}, {"from": "a", "to": "b", "id": 1},
    ],
)
def test_a_bad_rule_is_a_422(client, member, body):
    r = client.post(f"{ME}/replacements", json=body, headers=member)
    assert r.status_code == 422, r.text
    assert client.get(f"{ME}/replacements", headers=member).json() == []


def test_the_limits_are_the_transcribers_in_bytes(client, member):
    assert client.post(ME, json={"term": "ñ" * 20}, headers=member).status_code == 201  # 40 bytes
    ok = {"from": "ñ" * 30, "to": "a" * 60}  # 60 bytes each
    assert client.post(f"{ME}/replacements", json=ok, headers=member).status_code == 201


@pytest.mark.parametrize("bad", ["abc", "0", "-1", str(2**63), "9" * 40])
def test_a_bad_id_is_a_422_never_a_500(client, member, owner, bad):
    for url, headers in (
        (f"{ME}/{bad}", member), (f"{ME}/replacements/{bad}", member),
        (f"{HOME}/{bad}", owner), (f"{HOME}/replacements/{bad}", owner),
    ):
        assert client.delete(url, headers=headers).status_code == 422, url


# --- caps (C-G6, API side) --------------------------------------------------------------------------


def test_a_manual_add_at_the_cap_is_409_vocabulary_full(client, member, db_engine):
    with Session(db_engine) as s:
        user = s.exec(select(VocabularyTermRecord)).first()
        assert user is None
    uid = client.get("/auth/me", headers=member).json()["user"]["id"]
    with Session(db_engine) as s:
        for i in range(vocab.MAX_PER_OWNER):
            s.add(VocabularyTermRecord(home_id="home", user_id=uid, term=f"t{i}", term_key=f"t{i}",
                                       source="manual"))
            s.add(VocabularyReplacementRecord(home_id="home", user_id=uid, from_text=f"f{i}",
                                              from_key=f"f{i}", to_text="x", source="manual"))
        s.commit()
    r = client.post(ME, json={"term": "uno-mas"}, headers=member)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "vocabulary_full"}
    assert "uno-mas" not in r.text
    r = client.post(f"{ME}/replacements", json={"from": "otra", "to": "x"}, headers=member)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "vocabulary_full"}
    assert len(client.get(ME, headers=member).json()) == vocab.MAX_PER_OWNER
    # An existing term is not "one more": it is still accepted.
    assert client.post(ME, json={"term": "T5"}, headers=member).status_code == 200


# --- the household's --------------------------------------------------------------------------------


def test_an_admin_manages_the_household_vocabulary(client, owner, member):
    r = client.post(HOME, json={"term": TERM}, headers=owner)
    assert r.status_code == 201, r.text
    term = r.json()
    r = client.post(f"{HOME}/replacements", json={"from": FROM, "to": TO}, headers=owner)
    assert r.status_code == 201
    rule = r.json()
    assert client.post(HOME, json={"term": TERM}, headers=owner).status_code == 200
    assert [t["id"] for t in client.get(HOME, headers=owner).json()] == [term["id"]]
    assert [x["id"] for x in client.get(f"{HOME}/replacements", headers=owner).json()] == [rule["id"]]
    # It is the household's, not the admin's: their personal list stays empty.
    assert client.get(ME, headers=owner).json() == []
    assert client.delete(f"{HOME}/{term['id']}", headers=owner).status_code == 204
    assert client.delete(f"{HOME}/replacements/{rule['id']}", headers=owner).status_code == 204
    assert client.delete(f"{HOME}/{term['id']}", headers=owner).status_code == 404


def test_the_household_routes_need_home_admin_and_an_admin_role(client, owner, member, reviewer, tv):
    mine = client.post(ME, json={"term": "Mia"}, headers=reviewer).json()
    entry = client.post(HOME, json={"term": "Casa"}, headers=owner).json()
    # A member without `home:read` or with it but no admin role: never, reading included.
    for headers in (member, reviewer, tv):
        for method, url, body in (
            ("GET", HOME, None), ("GET", f"{HOME}/replacements", None),
            ("POST", HOME, {"term": "x"}), ("POST", f"{HOME}/replacements", {"from": "a", "to": "b"}),
            ("DELETE", f"{HOME}/{entry['id']}", None),
        ):
            r = client.request(method, url, headers=headers, **({"json": body} if body else {}))
            assert r.status_code == 403, (method, url, r.text)
    assert client.get(HOME).status_code == 401
    # And none of those attempts changed anything.
    assert [t["term"] for t in client.get(HOME, headers=owner).json()] == ["Casa"]
    assert client.get(ME, headers=reviewer).json()[0]["id"] == mine["id"]


def test_the_machine_manages_a_home_that_exists_and_a_foreign_home_is_a_404(
    client, owner, admin_headers
):
    assert client.post(HOME, json={"term": "Casa"}, headers=admin_headers).status_code == 201
    assert client.get("/homes/nope/vocabulary", headers=admin_headers).status_code == 404
    assert client.post("/homes/nope/vocabulary", json={"term": "x"}, headers=admin_headers).status_code == 404
    # An admin of this home never reaches another home's routes (and cannot probe its id).
    assert client.get("/homes/otro/vocabulary", headers=owner).status_code == 404
    assert client.delete("/homes/otro/vocabulary/1", headers=owner).status_code == 404


def test_the_household_cap_is_409_too(client, owner, db_engine):
    with Session(db_engine) as s:
        for i in range(vocab.MAX_PER_OWNER):
            s.add(VocabularyTermRecord(home_id="home", user_id=None, term=f"t{i}", term_key=f"t{i}",
                                       source="manual"))
        s.commit()
    r = client.post(HOME, json={"term": "mas"}, headers=owner)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "vocabulary_full"}


def test_deleting_the_person_deletes_their_vocabulary_through_the_api(client, owner, db_engine):
    other = _device(db_engine, "movil-x", ["conversations:write"], _add_user(db_engine, "equis"))
    assert client.post(ME, json={"term": "Suyo"}, headers=other).status_code == 201
    uid = client.get("/auth/me", headers=other).json()["user"]["id"]
    assert client.delete(f"/home/users/{uid}", headers=owner).status_code == 204
    _erase_person(uid)
    with Session(db_engine) as s:
        assert s.exec(select(VocabularyTermRecord)).all() == []


# --- privacy (C-G5, C-G13) ----------------------------------------------------------------------------


def test_no_text_reaches_a_log_an_error_or_the_audit(client, owner, member, db_engine, caplog):
    caplog.set_level(logging.DEBUG)
    bodies = []
    for headers in (member, owner):
        bodies += [
            client.post(ME, json={"term": TERM}, headers=headers),
            client.post(f"{ME}/replacements", json={"from": FROM, "to": TO}, headers=headers),
            client.post(f"{ME}/replacements", json={"from": FROM, "to": "otra"}, headers=headers),  # 409
            client.post(ME, json={"term": TERM + ZWSP}, headers=headers),  # 422
            client.post(ME, json={"term": "Z" * 80}, headers=headers),  # 422
            client.get(ME, headers=headers), client.get(f"{ME}/replacements", headers=headers),
        ]
    bodies += [
        client.post(HOME, json={"term": TERM + "casa"}, headers=owner),
        client.post(f"{HOME}/replacements", json={"from": FROM + "casa", "to": TO}, headers=owner),
        client.post(HOME, json={"term": TERM + RLO}, headers=owner),
    ]
    entries = client.get(ME, headers=member).json()
    bodies.append(client.delete(f"{ME}/{entries[0]['id']}", headers=member))
    bodies.append(client.delete(f"{HOME}/9999", headers=owner))
    assert {r.status_code for r in bodies} >= {200, 201, 204, 404, 409, 422}

    secret = (TERM, FROM, TO)
    # Errors never echo the submitted text (a read legitimately returns the person's own).
    for r in bodies:
        if r.status_code >= 400:
            assert not any(s in r.text for s in secret), r.text
    assert not any(s in caplog.text for s in secret)
    assert not any(s in _all_audit_text(db_engine) for s in secret)


def test_a_write_leaves_a_row_with_ids_only(client, owner, member, db_engine):
    term = client.post(ME, json={"term": TERM}, headers=member).json()
    client.post(ME, json={"term": TERM}, headers=member)  # a duplicate changes nothing: no row
    client.delete(f"{ME}/{term['id']}", headers=member)
    house = client.post(HOME, json={"term": TERM + "x"}, headers=owner).json()
    client.delete(f"{HOME}/{house['id']}", headers=owner)
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(
            AuditEventRecord.resource_type == "vocabulary")).all()
    by = [(r.action, r.target, r.outcome, r.resource_id, r.effect) for r in rows]
    assert by == [
        ("self.vocabulary.write", "term", "added", str(term["id"]), "allow"),
        ("self.vocabulary.write", "term", "deleted", str(term["id"]), "allow"),
        ("home.vocabulary.write", "term", "added", str(house["id"]), "allow"),
        ("home.vocabulary.write", "term", "deleted", str(house["id"]), "allow"),
    ]
    assert all(r.detail is None for r in rows)


def test_a_household_write_is_refused_when_its_audit_row_cannot_be_written(
    client, owner, db_engine, monkeypatch
):
    from fogar_gateway.api import vocabulary_routes
    from fogar_gateway.services.audit import AuditUnavailable

    def boom(*_a, **_k):
        raise AuditUnavailable

    real = vocabulary_routes.add_audit
    monkeypatch.setattr(vocabulary_routes, "add_audit", boom)
    r = client.post(HOME, json={"term": "Casa"}, headers=owner)
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}
    monkeypatch.setattr(vocabulary_routes, "add_audit", real)
    assert client.get(HOME, headers=owner).json() == []  # no row, no change


def test_an_admin_adding_a_learned_household_term_makes_it_manual_and_audits_it(
    client, owner, db_engine
):
    vocab.add_term("home", None, "Casa", source="learned")
    vocab.add_rule("home", None, "hogar", "casa", source="learned")
    assert client.post(HOME, json={"term": "casa"}, headers=owner).status_code == 200
    r = client.post(f"{HOME}/replacements", json={"from": "hogar", "to": "casa"}, headers=owner)
    assert r.status_code == 200
    assert client.get(HOME, headers=owner).json()[0]["source"] == "manual"
    assert client.get(f"{HOME}/replacements", headers=owner).json()[0]["source"] == "manual"
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(
            AuditEventRecord.action == "home.vocabulary.write")).all()
    assert sorted((r.target, r.outcome) for r in rows) == [("rule", "added"), ("term", "added")]
    # Asking again changes nothing and leaves no new row.
    assert client.post(HOME, json={"term": "casa"}, headers=owner).status_code == 200
    with Session(db_engine) as s:
        assert len(s.exec(select(AuditEventRecord).where(
            AuditEventRecord.action == "home.vocabulary.write")).all()) == 2


# --- rate limit (S2) --------------------------------------------------------------------------------


def test_a_persons_writes_are_rate_limited_per_person(client, member, owner, db_engine, monkeypatch):
    from fogar_gateway.api import vocabulary_routes as routes

    now = [1000.0]
    monkeypatch.setattr(routes, "_clock", lambda: now[0])
    n = routes.WRITES_PER_MINUTE
    for i in range(n):
        assert client.post(ME, json={"term": f"t{i}"}, headers=member).status_code == 201
        now[0] += 0.5
    r = client.post(ME, json={"term": "extra"}, headers=member)
    assert r.status_code == 429 and r.json()["detail"] == {"code": "too_many_writes"}
    assert r.headers["Retry-After"] == str(int(60 - n * 0.5))  # until the oldest leaves the window
    # Deletes and rules count too; reads, the household's routes and another person do not.
    assert client.post(f"{ME}/replacements", json={"from": "a", "to": "b"}, headers=member).status_code == 429
    assert client.delete(f"{ME}/1", headers=member).status_code == 429
    assert client.get(ME, headers=member).status_code == 200
    assert client.post(ME, json={"term": "mine"}, headers=owner).status_code == 201
    assert client.post(HOME, json={"term": "casa"}, headers=owner).status_code == 201
    with Session(db_engine) as s:  # a refused write leaves no row, the others keep theirs
        audited = s.exec(select(AuditEventRecord).where(
            AuditEventRecord.action == "self.vocabulary.write")).all()
    assert len(audited) == n + 1
    now[0] += 60
    assert client.post(ME, json={"term": "extra"}, headers=member).status_code == 201


# --- database errors never carry a text (S1) -------------------------------------------------------

SENTINEL = "Zq7Centinela"


def test_a_constraint_failure_that_repeats_is_409_and_leaks_no_text(
    client, owner, db_engine, monkeypatch, caplog
):
    """A real IntegrityError (the audit hook inserts a twin of the row) twice in a row: the
    answer and the logs carry no part of the statement's parameters."""
    from fogar_gateway.api import vocabulary_routes
    from fogar_gateway.db.models import VocabularyTermRecord

    def twin(session, *_a, **_k):
        session.add(VocabularyTermRecord(
            home_id="home", user_id=None, term=SENTINEL, term_key=SENTINEL.casefold(),
            source="manual",
        ))
        session.flush()

    monkeypatch.setattr(vocabulary_routes, "add_audit", twin)
    caplog.set_level(logging.DEBUG)
    r = client.post(HOME, json={"term": SENTINEL}, headers=owner)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "vocabulary_conflict"}
    assert SENTINEL not in r.text and SENTINEL not in caplog.text
    assert db_engine.hide_parameters is True


@pytest.mark.parametrize("path", ["me", "home"])
def test_a_busy_database_is_503_and_leaks_no_text(client, owner, member, monkeypatch, caplog, path):
    from sqlalchemy.exc import OperationalError

    def locked(*_a, **_k):
        # as a driver error built with its parameters (an engine without `hide_parameters`)
        raise OperationalError("INSERT INTO vocabulary_terms", {"term": SENTINEL}, Exception("locked"))

    monkeypatch.setattr(vocab, "_make_room", locked)
    caplog.set_level(logging.DEBUG)
    url, headers = (ME, member) if path == "me" else (HOME, owner)
    for r in (
        client.post(url, json={"term": SENTINEL}, headers=headers),
        client.post(f"{url}/replacements", json={"from": SENTINEL, "to": "x"}, headers=headers),
    ):
        assert r.status_code == 503 and r.json()["detail"] == {"code": "database_busy"}
        assert SENTINEL not in r.text
    assert SENTINEL not in caplog.text
