# ruff: noqa: F811 — los fixtures se importan de test_tools_routes
"""`/system/config/voice` and `/system/restart`: the dashboard's voice settings, with fake
verifiers (never a real service), sentinel secrets and a throwaway config.env. A restart is
always mocked at `subprocess`/`os.kill` level: nothing here touches a real service."""

import hashlib
import json
import logging
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from fogar_gateway.api import config_routes
from fogar_gateway.cli import config as cfg
from fogar_gateway.cli import verify
from fogar_gateway.db.models import AuditEventRecord, ClientRecord
from fogar_gateway.services import supervisor
from fogar_gateway.services.auth import hash_key
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_auth import _add_user
from tests.integration.test_tools_routes import ADMIN_SCOPES, member, owner  # noqa: F401

MACHINE = {"x-admin-token": ADMIN_TOKEN}
OLD_STT, OLD_TTS = "SENTINEL-OLD-STT-9c1e", "SENTINEL-OLD-TTS-4b7d"
NEW_STT, NEW_TTS, NEW_KEY = "SENTINEL-NEW-STT-5a2f", "SENTINEL-NEW-TTS-8e0c", "SENTINEL-NEW-KEY-1d6b"
SECRETS = (OLD_STT, OLD_TTS, NEW_STT, NEW_TTS, NEW_KEY)
BASE_CONFIG = f"""# gateway config
STT_PROVIDER=fogar
TRANSCRIBER_WS_URL=127.0.0.1:8003
TRANSCRIBER_TOKEN={OLD_STT}
TTS_PROVIDER=fogar
TTS_WS_URL=127.0.0.1:8005
TTS_TOKEN={OLD_TTS}
STT_ENDPOINTING_MS=1000
"""
GET, VERIFY, PUT, RESTART = (
    "/system/config/voice", "/system/config/voice/verify", "/system/config/voice", "/system/restart")
WRITE = "system.config.write"


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    monkeypatch.setattr(config_routes, "RATE_LIMIT_S", 0.0)
    monkeypatch.setattr(config_routes, "RESTART_DELAY_S", 0.0)
    monkeypatch.setattr(config_routes, "RESTART_GAP_S", 0.0)


class Probes:
    """The three verifiers, faked: what they were asked and what they answer."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.verdicts: dict[str, verify.Verdict] = {}
        self.during = None  # called inside a verification (e.g. the CLI saves meanwhile)

    def _make(self, name: str):
        async def verifier(*args):
            label = name if name != "elevenlabs" else f"elevenlabs_{args[0]}"
            self.calls.append((label, args))
            if self.during:
                self.during()
            return self.verdicts.get(label, verify.Verdict(True, "ok", f"{label} responde"))

        return verifier

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def probes(monkeypatch):
    p = Probes()
    monkeypatch.setattr(verify, "verify_fogar_stt", p._make("stt"))
    monkeypatch.setattr(verify, "verify_fogar_tts", p._make("tts"))
    monkeypatch.setattr(verify, "verify_elevenlabs", p._make("elevenlabs"))
    return p


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setenv("FOGAR_GATEWAY_HOME", str(base))
    for key in config_routes.VOICE_KEYS:  # a developer's real environment must not shadow config.env
        monkeypatch.delenv(key, raising=False)
    path = base / "config.env"
    path.write_text(BASE_CONFIG)
    return path


@pytest.fixture
def env(config_file, client, probes):
    # The test client is a loopback peer behind a proxy header: a secret only travels when that
    # proxy says HTTPS (`login_transport_ok`). Tests of the insecure case override it per request.
    client.headers["x-forwarded-proto"] = "https"
    return SimpleNamespace(client=client, path=config_file, probes=probes)


def _device(db_engine, cid: str, scopes: list[str], role: str | None) -> dict:
    key = f"key-{cid}"
    user = _add_user(db_engine, cid, role) if role else None
    with Session(db_engine) as s:
        s.add(ClientRecord(id=cid, name=cid, key_hash=hash_key(key), user_id=user,
                           scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer {key}"}


@pytest.fixture
def admin(db_engine):
    return _device(db_engine, "admin-dev", ADMIN_SCOPES, "admin")


@pytest.fixture
def household(db_engine):
    return _device(db_engine, "salon", ADMIN_SCOPES, None)  # no person: never an admin


@pytest.fixture
def admin_without_home_admin(db_engine):
    return _device(db_engine, "admin-sin", ["home:read", "conversations:read"], "admin")


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _etag(env, headers) -> str:
    return env.client.get(GET, headers=headers).json()["etag"]


def _put(env, headers, body, etag=None):
    return env.client.put(PUT, json=body, headers={**headers, "If-Match": etag or _etag(env, headers)})


def _rows(db_engine, action: str | None = None, outcome: str | None = None) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        query = select(AuditEventRecord)
        if action:
            query = query.where(AuditEventRecord.action == action)
        if outcome:
            query = query.where(AuditEventRecord.outcome == outcome)
        return list(s.exec(query).all())


def _writes(db_engine) -> list[AuditEventRecord]:
    """The rows of what a save did (not the `verify` rows of the probes it ran)."""
    return [row for row in _rows(db_engine, WRITE) if row.outcome != "verify"]


def _probe_rows(db_engine) -> list[str]:
    return [row.target for row in _rows(db_engine) if row.outcome == "verify"]


def _no_leak(*texts: str) -> None:
    for text in texts:
        for secret in SECRETS:
            assert secret not in text, f"{secret} leaked"


# ---------------------------------------------------------------------------
# C1, C2: who sees what
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "admin", "machine"])
def test_c1_get_shows_the_saved_values_without_secrets(env, owner, admin, who):
    headers = {"owner": owner, "admin": admin, "machine": MACHINE}[who]
    r = env.client.get(GET, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "stt": {"provider": "fogar", "url": "127.0.0.1:8003", "token_set": True, "partials": True},
        "tts": {"provider": "fogar", "url": "127.0.0.1:8005", "token_set": True},
        "stt_fallback": "off", "stt_endpointing_ms": 1000,
        "elevenlabs": {"api_key_set": False, "tts_voice": "gc61tTk93h3LBXPxew2V"},
        "pending_restart": False, "etag": _sha(env.path),
    }
    assert r.headers["etag"] == f'"{_sha(env.path)}"' and r.headers["cache-control"] == "no-store"
    _no_leak(r.text, str(r.headers))


@pytest.mark.parametrize("who", ["member", "household", "admin_without_home_admin"])
@pytest.mark.parametrize("method, path, body", [
    ("GET", GET, None),
    ("POST", VERIFY, {}),
    ("PUT", PUT, {}),
    ("POST", RESTART, None),
])
def test_c2_a_member_or_a_household_device_is_403(env, request, who, method, path, body):
    headers = {**request.getfixturevalue(who), "If-Match": _sha(env.path)}
    r = env.client.request(method, path, json=body, headers=headers)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope", (who, method, path)
    assert env.probes.calls == [] and _sha(env.path) == hashlib.sha256(BASE_CONFIG.encode()).hexdigest()


def test_no_credentials_is_401(env):
    assert env.client.get(GET).status_code == 401


# ---------------------------------------------------------------------------
# C3, C4, C5, C6, C7: verify and save
# ---------------------------------------------------------------------------


PLAIN_HTTP = {"x-forwarded-proto": "http"}  # the proxy in front says the hop was clear text
SECRET_BODIES = [
    {"stt": {"provider": "fogar", "token": NEW_STT}},
    {"tts": {"provider": "fogar", "token": ""}},  # even "no key" is a secret field
    {"elevenlabs": {"api_key": NEW_KEY}},
]


@pytest.mark.parametrize("body", SECRET_BODIES)
def test_s2_a_secret_over_clear_text_is_403_insecure_transport(env, owner, body):
    before = env.path.read_bytes()
    r = env.client.post(VERIFY, json=body, headers={**owner, **PLAIN_HTTP})
    assert r.status_code == 403 and r.json()["detail"] == "insecure_transport"
    r = env.client.put(PUT, json=body, headers={**owner, **PLAIN_HTTP, "If-Match": _etag(env, owner)})
    assert r.status_code == 403 and r.json()["detail"] == "insecure_transport"
    assert env.probes.calls == [] and env.path.read_bytes() == before
    _no_leak(r.text)


def test_s2_a_change_without_secrets_still_works_over_clear_text(env, owner):
    headers = {**owner, **PLAIN_HTTP}
    body = {"stt_endpointing_ms": 800, "stt": {"provider": "fogar"}}
    assert env.client.post(VERIFY, json=body, headers=headers).status_code == 200
    r = env.client.put(PUT, json=body, headers={**headers, "If-Match": _etag(env, owner)})
    assert r.status_code == 200, r.text
    assert "STT_ENDPOINTING_MS=800" in env.path.read_text()


def test_s2_a_secret_over_https_is_fine(env, owner):
    r = env.client.post(VERIFY, json=SECRET_BODIES[0], headers=owner)  # the fixture's default hop is https
    assert r.status_code == 200


def test_c3_verify_checks_the_services_and_writes_nothing(env, owner):
    before = _sha(env.path)
    body = {"stt": {"provider": "fogar", "url": "127.0.0.1:9003", "token": NEW_STT}}
    r = env.client.post(VERIFY, json=body, headers=owner)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "results": [
        {"part": "stt", "ok": True, "reason": "ok", "detail": "stt responde"}]}
    assert env.probes.calls == [("stt", ("127.0.0.1:9003", NEW_STT))]
    assert _sha(env.path) == before
    assert env.client.get(GET, headers=owner).json()["pending_restart"] is False


def test_s4_details_do_not_echo_the_address_so_a_weak_saved_secret_cannot_be_probed(env, owner):
    env.path.write_text(BASE_CONFIG.replace(OLD_STT, "a1"))  # a short, guessable saved secret
    env.probes.verdicts["stt"] = verify.Verdict(False, "unreachable", "El servicio de STT no responde en a1.b2:1.")
    body = {"stt": {"provider": "fogar", "url": "a1.b2:1", "token": NEW_STT}}
    detail = env.client.post(VERIFY, json=body, headers=owner).json()["results"][0]["detail"]
    assert detail == "El servicio de STT no responde."  # no address, and no mask that depends on a secret
    assert "•" not in detail and "a1" not in detail


def test_s4_only_the_secrets_of_this_body_are_masked(env, owner):
    env.probes.verdicts["stt"] = verify.Verdict(False, "rejected", f"rechazó {NEW_STT} y {OLD_TTS}")
    body = {"stt": {"provider": "fogar", "token": NEW_STT}}
    detail = env.client.post(VERIFY, json=body, headers=owner).json()["results"][0]["detail"]
    assert detail == f"rechazó •••• y {OLD_TTS}"


def test_s7_every_probe_is_audited_with_its_host_and_port_and_no_secret(env, owner, db_engine):
    body = {"stt": {"provider": "fogar", "url": "10.0.0.7:9003", "token": NEW_STT},
            "tts": {"provider": "fogar", "url": "[2001:db8::5]:8005", "token": NEW_TTS},
            "elevenlabs": {"api_key": NEW_KEY}}
    assert env.client.post(VERIFY, json=body, headers=owner).status_code == 200
    assert sorted(_probe_rows(db_engine)) == [
        "elevenlabs:elevenlabs", "stt:10.0.0.7:9003", "tts:[2001:db8::5]:8005"]  # no userinfo
    assert {row.action for row in _rows(db_engine, outcome="verify")} == {"system.config.read"}
    _no_leak(*(str(row.model_dump()) for row in _rows(db_engine)))
    assert "pw@" not in str([row.model_dump() for row in _rows(db_engine)])


def test_s7_a_save_audits_its_probes_too(env, owner, db_engine):
    assert _put(env, owner, {"tts": {"provider": "fogar", "token": NEW_TTS}}).status_code == 200
    assert _probe_rows(db_engine) == ["tts:127.0.0.1:8005"]


@pytest.mark.parametrize("address", [
    "169.254.169.254:80", "169.254.0.1:8003", "[fe80::1]:8003", "[fd00:ec2::254]:80",
    "[::ffff:169.254.169.254]:80", "2852039166:80", "0xa9fea9fe:80"])
def test_s7_link_local_and_metadata_addresses_are_never_probed(env, owner, db_engine, address):
    body = {"stt": {"provider": "fogar", "url": address, "token": ""}}
    for r in (env.client.post(VERIFY, json=body, headers=owner), _put(env, owner, body)):
        assert r.json()["results"][0]["part"] == "stt" and r.json()["results"][0]["reason"] == "invalid"
        assert r.json()["ok"] is False
    assert env.probes.calls == [] and _probe_rows(db_engine) == []
    assert "169.254" not in env.path.read_text()


@pytest.mark.parametrize("address", ["10.0.0.7:8003", "localhost:8003", "[2001:db8::1]:8003", "192.168.1.5:1"])
def test_s7_other_addresses_are_probed(env, owner, address):
    body = {"stt": {"provider": "fogar", "url": address, "token": ""}}
    assert env.client.post(VERIFY, json=body, headers=owner).json()["ok"] is True
    assert env.probes.calls == [("stt", (address, ""))]


def test_c3_a_failing_verify_answers_200_with_ok_false(env, owner):
    env.probes.verdicts["stt"] = verify.Verdict(False, "rejected", "El servicio de STT rechazó la clave.")
    r = env.client.post(VERIFY, json={"stt": {"provider": "fogar", "token": NEW_STT}}, headers=owner)
    assert r.status_code == 200
    assert r.json() == {"ok": False, "results": [
        {"part": "stt", "ok": False, "reason": "rejected", "detail": "El servicio de STT rechazó la clave."}]}


def test_c4_a_failing_verification_is_a_422_and_the_file_is_untouched(env, owner, db_engine):
    env.probes.verdicts["stt"] = verify.Verdict(False, "unreachable", "El servicio de STT no responde en x.")
    before = env.path.read_bytes()
    body = {"stt": {"provider": "fogar", "url": "127.0.0.1:9999", "token": NEW_STT},
            "stt_endpointing_ms": 500}
    r = _put(env, owner, body)
    assert r.status_code == 422
    assert r.json() == {"ok": False, "results": [
        {"part": "stt", "ok": False, "reason": "unreachable", "detail": "El servicio de STT no responde en x."}]}
    assert env.path.read_bytes() == before  # nothing at all, the endpointing included
    rows = _writes(db_engine)
    assert len(rows) == 1 and rows[0].outcome == "verify_failed:stt:unreachable"
    assert rows[0].target == "TRANSCRIBER_WS_URL,TRANSCRIBER_TOKEN,STT_ENDPOINTING_MS"  # keys, not values
    _no_leak(r.text, str(rows[0].model_dump()))


MANY_KEYS = {"stt": {"provider": "fogar", "url": "10.0.0.7:9003", "token": NEW_STT},
             "tts": {"provider": "fogar", "url": "10.0.0.7:9005", "token": NEW_TTS},
             "stt_fallback": "elevenlabs", "stt_endpointing_ms": 500,
             "elevenlabs": {"api_key": NEW_KEY, "tts_voice": "voice123"}}  # too many names for one row


def _all_targets(rows) -> str:
    return ",".join(row.target for row in rows)


def test_r7_a_verify_failure_audits_every_chunk_of_keys_like_applied(env, owner, db_engine):
    env.probes.verdicts["stt"] = verify.Verdict(False, "unreachable", "no")
    assert _put(env, owner, MANY_KEYS).status_code == 422
    rows = _writes(db_engine)
    assert len(rows) == 2 and {r.outcome for r in rows} == {"verify_failed:stt:unreachable"}
    assert _all_targets(rows) == "TRANSCRIBER_WS_URL,TRANSCRIBER_TOKEN,TTS_WS_URL,TTS_TOKEN,STT_FALLBACK," \
        "STT_ENDPOINTING_MS,ELEVENLABS_API_KEY,ELEVENLABS_TTS_DEFAULT_VOICE"


def test_r7_a_write_failure_audits_every_chunk_too(env, owner, db_engine, monkeypatch):
    monkeypatch.setattr(cfg, "write_edits", lambda edits: (_ for _ in ()).throw(OSError(13, "denied")))
    assert _put(env, owner, MANY_KEYS).status_code == 500
    rows = _writes(db_engine)
    assert [r.outcome for r in rows] == ["applied", "applied", "write_failed", "write_failed"]
    assert _all_targets(rows[:2]) == _all_targets(rows[2:])


def test_c4_a_working_provider_never_goes_off_by_itself(env, owner):
    env.probes.verdicts["stt"] = verify.Verdict(False, "timeout", "El servicio de STT no contestó a tiempo.")
    r = _put(env, owner, {"stt": {"provider": "fogar", "token": NEW_STT}})
    assert r.status_code == 422
    assert "STT_PROVIDER=off" not in env.path.read_text()
    assert env.client.get(GET, headers=owner).json()["stt"]["provider"] == "fogar"


def test_c5_a_passing_save_leaves_the_file_as_config_set_would(env, owner, db_engine, tmp_path, monkeypatch):
    original = env.path.read_text()
    body = {"stt": {"provider": "fogar", "url": "127.0.0.1:9003", "token": NEW_STT},
            "stt_endpointing_ms": 800,
            "elevenlabs": {"api_key": NEW_KEY, "tts_voice": "voice123"}}
    changes = {"TRANSCRIBER_WS_URL": "127.0.0.1:9003", "TRANSCRIBER_TOKEN": NEW_STT,
               "STT_ENDPOINTING_MS": "800", "ELEVENLABS_API_KEY": NEW_KEY,
               "ELEVENLABS_TTS_DEFAULT_VOICE": "voice123"}
    r = _put(env, owner, body)
    assert r.status_code == 200, r.text
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "config.env").write_text(original)
    with monkeypatch.context() as m:
        m.setenv("FOGAR_GATEWAY_HOME", str(ref))
        for key, value in changes.items():
            cfg._apply(None, key, value)  # what `fogar-gw config set KEY` runs, one key at a time
    assert env.path.read_text() == (ref / "config.env").read_text()
    assert env.path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in env.path.parent.iterdir()] == ["config.env"]  # no temp left behind
    answer = r.json()
    assert answer["pending_restart"] is True and answer["changed"] == list(changes)
    assert answer["etag"] == _sha(env.path) and answer["elevenlabs"] == {
        "api_key_set": True, "tts_voice": "voice123"}
    assert env.client.get(GET, headers=owner).json()["pending_restart"] is True
    rows = _writes(db_engine)
    assert len(rows) == 1 and (rows[0].effect, rows[0].outcome, rows[0].actor_kind) == ("allow", "applied", "person")
    assert rows[0].target == ",".join(changes)  # the keys, never a value
    assert env.probes.names() == ["stt", "elevenlabs_stt"]  # the new key is verified once, nobody uses it yet
    _no_leak(r.text, str(rows[0].model_dump()))


def test_live_captions_are_shown_by_get_as_saved(env, owner):
    assert env.client.get(GET, headers=owner).json()["stt"]["partials"] is True  # the default
    env.path.write_text(BASE_CONFIG + "TRANSCRIBER_PARTIALS=false\n")
    assert env.client.get(GET, headers=owner).json()["stt"]["partials"] is False


def test_an_admin_can_turn_live_captions_off_and_the_file_is_what_config_set_leaves(
        env, admin, db_engine, tmp_path, monkeypatch):
    original = env.path.read_text()
    r = _put(env, admin, {"transcriber_partials": False})  # not an owner key (D-UI3b), no probe
    assert r.status_code == 200, r.text
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "config.env").write_text(original)
    with monkeypatch.context() as m:
        m.setenv("FOGAR_GATEWAY_HOME", str(ref))
        cfg._apply(None, "TRANSCRIBER_PARTIALS", "false")  # `fogar-gw config set TRANSCRIBER_PARTIALS false`
    assert env.path.read_text() == (ref / "config.env").read_text()
    assert "TRANSCRIBER_PARTIALS=false\n" in env.path.read_text()
    answer = r.json()
    assert answer["changed"] == ["TRANSCRIBER_PARTIALS"] and answer["stt"]["partials"] is False
    assert answer["pending_restart"] is True and env.probes.calls == []
    (row,) = _writes(db_engine)
    assert (row.outcome, row.target, row.detail) == ("applied", "TRANSCRIBER_PARTIALS", None)
    # and back on: the value is the lowercase form too
    assert _put(env, admin, {"transcriber_partials": True}).json()["stt"]["partials"] is True
    assert "TRANSCRIBER_PARTIALS=true\n" in env.path.read_text()


@pytest.mark.parametrize("raw, value", [
    ("on", True), ("off", False), ("1", True), ("0", False), ("True", True), ("FALSE", False),
])
def test_a_saved_non_canonical_live_captions_value_reads_back_and_is_not_rewritten(env, admin, raw, value):
    """config.env written by hand: GET shows the bool and saving the same bool changes nothing."""
    env.path.write_text(BASE_CONFIG + f"TRANSCRIBER_PARTIALS={raw}\n")
    assert env.client.get(GET, headers=admin).json()["stt"]["partials"] is value
    before = env.path.read_bytes()
    r = _put(env, admin, {"transcriber_partials": value})
    assert r.status_code == 200 and r.json()["changed"] == [] and env.path.read_bytes() == before


def test_live_captions_alone_are_not_probed_and_the_same_value_writes_nothing(env, admin, db_engine):
    r = env.client.post(VERIFY, json={"transcriber_partials": False}, headers=admin)
    assert r.status_code == 200 and r.json() == {"ok": True, "results": []} and env.probes.calls == []
    before = env.path.read_bytes()
    r = _put(env, admin, {"transcriber_partials": True})  # already the default
    assert r.status_code == 200 and r.json()["changed"] == [] and env.path.read_bytes() == before
    assert _writes(db_engine) == []


@pytest.mark.parametrize("saved_stt, body_stt", [
    ("off", None),  # saved STT is not fogar
    ("fogar", {"provider": "off"}),  # the same body moves it away from fogar
])
def test_live_captions_with_another_stt_are_invalid_for_that_part(env, owner, saved_stt, body_stt):
    env.path.write_text(BASE_CONFIG.replace("STT_PROVIDER=fogar", f"STT_PROVIDER={saved_stt}"))
    before = env.path.read_bytes()
    body = {"transcriber_partials": False, **({"stt": body_stt} if body_stt else {})}
    for r in (env.client.post(VERIFY, json=body, headers=owner), _put(env, owner, body)):
        assert [(x["part"], x["reason"]) for x in r.json()["results"]] == [("transcriber_partials", "invalid")]
    assert _put(env, owner, body).status_code == 422
    assert env.probes.calls == [] and env.path.read_bytes() == before


def test_a_saved_live_captions_value_with_another_stt_never_blocks_other_saves(env, owner):
    env.path.write_text(BASE_CONFIG.replace("STT_PROVIDER=fogar", "STT_PROVIDER=off")
                        + "TRANSCRIBER_PARTIALS=false\n")
    r = _put(env, owner, {"stt_endpointing_ms": 800})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["STT_ENDPOINTING_MS"] and "TRANSCRIBER_PARTIALS=false" in env.path.read_text()


@pytest.mark.parametrize("value", ["false", "true", 0, 1, "no"])
def test_live_captions_must_be_a_real_boolean(env, owner, value):
    before = env.path.read_bytes()
    for r in (env.client.post(VERIFY, json={"transcriber_partials": value}, headers=owner),
              _put(env, owner, {"transcriber_partials": value})):
        assert r.status_code == 422, r.text
    assert env.path.read_bytes() == before


def test_s8_an_applied_save_records_the_new_providers_and_addresses_but_no_secret(env, owner, db_engine):
    body = {"stt": {"provider": "fogar", "url": "10.0.0.7:9003", "token": NEW_STT},
            "tts": {"provider": "off"}, "stt_endpointing_ms": 800}
    assert _put(env, owner, body).status_code == 200
    (row,) = _writes(db_engine)
    assert json.loads(row.detail) == {"stt_address": "10.0.0.7:9003", "tts_provider": "off"}
    _no_leak(row.detail)


def test_an_address_with_credentials_is_refused_and_never_probed(env, owner):
    """user:pw@host:port would be stored in config.env and shown by GET to every admin."""
    body = {"stt": {"provider": "fogar", "url": "user:pw@10.0.0.7:9003", "token": NEW_STT}}
    r = env.client.post(VERIFY, json=body, headers=owner)
    assert r.status_code == 200 and r.json()["results"][0]["reason"] == "invalid"
    assert env.probes.names() == []
    assert _put(env, owner, body).status_code == 422


def test_s8_a_save_that_changes_no_provider_or_address_has_no_detail(env, owner, db_engine):
    assert _put(env, owner, {"stt_endpointing_ms": 800, "stt": {"provider": "fogar", "token": NEW_STT}}
                ).status_code == 200
    assert [row.detail for row in _writes(db_engine)] == [None]


WHERE_THE_VOICE_GOES = [
    ({"stt": {"provider": "elevenlabs"}, "elevenlabs": {"api_key": NEW_KEY}}, "STT_PROVIDER"),
    ({"tts": {"provider": "off"}}, "TTS_PROVIDER"),
    ({"stt_fallback": "elevenlabs", "elevenlabs": {"api_key": NEW_KEY}}, "STT_FALLBACK"),
    ({"stt": {"provider": "fogar", "url": "10.0.0.7:9003", "token": NEW_STT}}, "TRANSCRIBER_WS_URL"),
    ({"tts": {"provider": "fogar", "url": "10.0.0.7:9005", "token": ""}}, "TTS_WS_URL"),
]
WHAT_AN_ADMIN_MAY_CHANGE = [
    {"stt": {"provider": "fogar", "token": NEW_STT}},
    {"tts": {"provider": "fogar", "url": "127.0.0.1:8005", "token": NEW_TTS}},  # the same address
    {"elevenlabs": {"api_key": NEW_KEY, "tts_voice": "voice123"}},
    {"stt_endpointing_ms": 800},
]


@pytest.mark.parametrize("body, key", WHERE_THE_VOICE_GOES)
def test_d_ui3b_an_admin_cannot_change_a_provider_or_an_address(env, admin, db_engine, body, key):
    before = env.path.read_bytes()
    for r in (env.client.post(VERIFY, json=body, headers=admin), _put(env, admin, body)):
        assert r.status_code == 403 and r.json()["detail"] == "owner_required", r.text
    assert env.probes.calls == [] and env.path.read_bytes() == before  # nothing probed, nothing written
    rows = _rows(db_engine, outcome="owner_required")
    assert len(rows) == 2 and {row.effect for row in rows} == {"deny"}  # audited, verify and PUT
    assert all(key in row.target.split(",") for row in rows)
    assert _probe_rows(db_engine) == [] and all(row.actor_kind == "person" for row in rows)
    _no_leak(str(rows[0].model_dump()))


@pytest.mark.parametrize("body, key", WHERE_THE_VOICE_GOES)
@pytest.mark.parametrize("who", ["owner", "machine"])
def test_d_ui3b_the_owner_and_the_machine_can(env, owner, who, body, key):
    headers = owner if who == "owner" else MACHINE
    assert env.client.post(VERIFY, json=body, headers=headers).status_code == 200
    assert _put(env, headers, body).status_code == 200


@pytest.mark.parametrize("body", WHAT_AN_ADMIN_MAY_CHANGE)
def test_d_ui3b_an_admin_can_change_secrets_the_voice_and_endpointing(env, admin, body):
    assert env.client.post(VERIFY, json=body, headers=admin).status_code == 200
    r = _put(env, admin, body)
    assert r.status_code == 200 and r.json()["changed"], r.text


def test_d_ui3b_the_denial_comes_before_the_throttle_and_the_other_checks(env, admin, monkeypatch):
    monkeypatch.setattr(config_routes, "RATE_LIMIT_S", 5.0)
    body = {"tts": {"provider": "off"}}
    for _ in range(3):  # never a 429: the denial does not use up the slot
        assert env.client.post(VERIFY, json=body, headers=admin).status_code == 403
    assert env.client.post(VERIFY, json={"stt_endpointing_ms": 500}, headers=admin).status_code == 200


def test_c5_the_machine_can_save_too_and_is_audited_as_the_system(env, db_engine):
    r = _put(env, MACHINE, {"stt_endpointing_ms": 0})
    assert r.status_code == 200 and "STT_ENDPOINTING_MS=0" in env.path.read_text()
    assert [row.actor_kind for row in _writes(db_engine)] == ["system"]


def test_c5_nothing_to_change_is_a_200_without_a_row_or_a_write(env, owner, db_engine):
    before = env.path.read_bytes()
    r = _put(env, owner, {"stt_endpointing_ms": 1000, "stt_fallback": "off"})
    assert r.status_code == 200 and r.json()["changed"] == [] and r.json()["pending_restart"] is False
    assert env.path.read_bytes() == before and _writes(db_engine) == []


def test_c6_an_omitted_secret_is_the_saved_one_for_the_saved_address(env, owner):
    r = _put(env, owner, {"stt": {"provider": "fogar", "url": "127.0.0.1:8003"}, "stt_endpointing_ms": 500})
    assert r.status_code == 200, r.text
    assert env.probes.calls == [("stt", ("127.0.0.1:8003", OLD_STT))]  # the saved key, its own address
    assert f"TRANSCRIBER_TOKEN={OLD_STT}" in env.path.read_text()
    assert r.json()["changed"] == ["STT_ENDPOINTING_MS"]


@pytest.mark.parametrize("kind, body", [
    ("stt", {"stt": {"provider": "fogar", "url": "127.0.0.1:9003"}}),
    ("tts", {"tts": {"provider": "fogar", "url": "10.0.0.9:8005"}}),
])
def test_s1_a_saved_secret_never_goes_to_a_new_address(env, owner, kind, body):
    before = env.path.read_bytes()
    for r in (env.client.post(VERIFY, json=body, headers=owner), _put(env, owner, body)):
        assert r.json()["ok"] is False
        assert r.json()["results"] == [{"part": kind, "ok": False, "reason": "token_required_for_new_url",
                                        "detail": r.json()["results"][0]["detail"]}]
    assert env.probes.calls == [] and env.path.read_bytes() == before  # never probed, never saved
    _no_leak(r.text)


def test_s1_a_new_address_with_its_own_token_is_probed_with_that_token(env, owner):
    body = {"stt": {"provider": "fogar", "url": "127.0.0.1:9003", "token": ""}}  # "" = no key, explicit
    assert _put(env, owner, body).status_code == 200
    assert env.probes.calls == [("stt", ("127.0.0.1:9003", ""))]


def test_c6_a_new_secret_replaces_the_saved_one_and_is_verified_first(env, owner):
    r = _put(env, owner, {"tts": {"provider": "fogar", "token": NEW_TTS}})
    assert r.status_code == 200
    assert env.probes.calls == [("tts", ("127.0.0.1:8005", NEW_TTS))]
    text = env.path.read_text()
    assert f"TTS_TOKEN={NEW_TTS}" in text and OLD_TTS not in text


def test_c6_an_explicit_empty_token_means_a_service_without_a_key(env, owner):
    assert _put(env, owner, {"tts": {"provider": "fogar", "token": ""}}).status_code == 200
    assert env.probes.calls == [("tts", ("127.0.0.1:8005", ""))]
    assert env.client.get(GET, headers=owner).json()["tts"]["token_set"] is False


def _with_tts_on_elevenlabs(env):
    env.path.write_text(BASE_CONFIG.replace("TTS_PROVIDER=fogar", "TTS_PROVIDER=elevenlabs")
                        + "ELEVENLABS_API_KEY=SENTINEL-OLD-KEY-0000\n")


def test_c6_a_new_elevenlabs_key_is_also_verified_for_the_other_kind_that_uses_it(env, owner):
    _with_tts_on_elevenlabs(env)
    r = _put(env, owner, {"stt": {"provider": "elevenlabs"}, "elevenlabs": {"api_key": NEW_KEY}})
    assert r.status_code == 200, r.text
    assert sorted(env.probes.names()) == ["elevenlabs_stt", "elevenlabs_tts"]
    assert all(args[1] == NEW_KEY for _, args in env.probes.calls)
    assert "STT_PROVIDER=elevenlabs" in env.path.read_text()


def test_c6_a_key_that_fails_for_the_other_kind_saves_nothing(env, owner):
    _with_tts_on_elevenlabs(env)
    before = env.path.read_bytes()
    env.probes.verdicts["elevenlabs_tts"] = verify.Verdict(False, "rejected", "ElevenLabs rechazó la clave.")
    r = _put(env, owner, {"elevenlabs": {"api_key": NEW_KEY}})  # only the key: tts uses it
    assert r.status_code == 422
    assert env.probes.names() == ["elevenlabs_tts"] and r.json()["results"][0]["part"] == "tts"
    assert env.path.read_bytes() == before


def test_c6_a_new_key_nobody_uses_is_still_verified_once(env, owner):
    assert _put(env, owner, {"elevenlabs": {"api_key": NEW_KEY}}).status_code == 200
    assert env.probes.calls == [("elevenlabs_stt", ("stt", NEW_KEY))]


def test_the_stt_fallback_goes_off_when_the_stt_is_no_longer_fogar(env, owner):
    env.path.write_text(BASE_CONFIG + "ELEVENLABS_API_KEY=SENTINEL-OLD-KEY-0000\nSTT_FALLBACK=elevenlabs\n")
    r = _put(env, owner, {"stt": {"provider": "elevenlabs"}})
    assert r.status_code == 200 and "STT_FALLBACK=off" in env.path.read_text()
    assert env.client.get(GET, headers=owner).json()["stt_fallback"] == "off"


def test_an_explicit_fallback_needs_a_fogar_stt_and_a_key(env, owner):
    r = env.client.post(VERIFY, json={"stt": {"provider": "off"}, "stt_fallback": "elevenlabs"}, headers=owner)
    assert r.json()["results"][0]["part"] == "stt_fallback" and r.json()["ok"] is False
    r = env.client.post(VERIFY, json={"stt_fallback": "elevenlabs"}, headers=owner)  # fogar, but no key
    assert [x["part"] for x in r.json()["results"]] == ["stt_fallback"] and env.probes.calls == []


def test_r3_a_saved_fallback_without_a_key_does_not_block_unrelated_saves(env, owner):
    env.path.write_text(BASE_CONFIG + "STT_FALLBACK=elevenlabs\n")  # saved, but no key anywhere
    r = _put(env, owner, {"stt_endpointing_ms": 800})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["STT_ENDPOINTING_MS"] and "STT_FALLBACK=elevenlabs" in env.path.read_text()
    r = env.client.post(VERIFY, json={"stt_fallback": "elevenlabs"}, headers=owner)  # asking for it still needs a key
    assert r.json()["ok"] is False and r.json()["results"][0]["part"] == "stt_fallback"


def test_a_stale_saved_fallback_does_not_turn_a_key_rotation_into_a_provider_change(env, admin):
    """STT on ElevenLabs with a leftover STT_FALLBACK=elevenlabs: an admin rotating the key is not
    asked for the owner, and the fallback line is left as it was."""
    env.path.write_text(BASE_CONFIG.replace("STT_PROVIDER=fogar", "STT_PROVIDER=elevenlabs")
                        + "STT_FALLBACK=elevenlabs\nELEVENLABS_API_KEY=old\n")
    r = _put(env, admin, {"elevenlabs": {"api_key": NEW_KEY}})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["ELEVENLABS_API_KEY"]
    assert "STT_FALLBACK=elevenlabs" in env.path.read_text()


@pytest.mark.parametrize("body, part", [
    ({"stt_endpointing_ms": 150}, "stt_endpointing_ms"),
    ({"stt": {"provider": "elevenlabs"}}, "elevenlabs"),  # no key anywhere: the gateway would not start
    ({"tts": {"provider": "fogar", "url": "ws://x:1"}}, "tts"),
])
def test_a_proposal_that_cannot_be_saved_is_rejected_without_calling_services(env, owner, body, part):
    before = env.path.read_bytes()
    r = _put(env, owner, body)
    assert r.status_code == 422, r.text
    assert [x["part"] for x in r.json()["results"]] == [part] and r.json()["results"][0]["reason"] == "invalid"
    assert env.probes.calls == [] and env.path.read_bytes() == before


def test_elevenlabs_without_a_voice_would_not_start_so_it_is_rejected(env, owner):
    body = {"tts": {"provider": "elevenlabs"}, "elevenlabs": {"api_key": NEW_KEY}}
    config_voice = env.path.read_text() + "ELEVENLABS_TTS_DEFAULT_VOICE=\n"
    env.path.write_text(config_voice)
    r = env.client.post(VERIFY, json=body, headers=owner)
    assert r.json()["ok"] is False and r.json()["results"][0]["part"] == "elevenlabs"


def test_c7_a_stale_etag_is_409_and_nothing_is_written(env, owner):
    etag = _etag(env, owner)
    env.path.write_text(env.path.read_text() + "# the CLI was here\n")  # `fogar-gw config set` meanwhile
    before = env.path.read_bytes()
    r = _put(env, owner, {"stt_endpointing_ms": 0}, etag=etag)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "config_changed"}
    assert env.path.read_bytes() == before and env.probes.calls == []


def test_c7_a_change_during_the_verification_is_caught_before_the_write(env, owner):
    env.probes.during = lambda: env.path.write_text(env.path.read_text() + "# CLI\n")
    r = _put(env, owner, {"stt": {"provider": "fogar", "url": "127.0.0.1:9003", "token": NEW_STT}})
    assert r.status_code == 409 and r.json()["detail"] == {"code": "config_changed"}
    assert "9003" not in env.path.read_text() and env.path.read_text().endswith("# CLI\n")


def test_s5_a_late_409_leaves_no_applied_row(env, owner, db_engine):
    env.probes.during = lambda: env.path.write_text(env.path.read_text() + "# CLI\n")
    r = _put(env, owner, {"stt": {"provider": "fogar", "token": NEW_STT}})
    assert r.status_code == 409
    assert [row.outcome for row in _writes(db_engine)] == []  # no row claims a write that never happened


def test_s5_a_failing_write_is_a_500_without_text_and_a_write_failed_row(env, owner, db_engine, monkeypatch):
    def boom(edits):
        raise OSError(28, f"No space left on device: {env.path}")

    monkeypatch.setattr(cfg, "write_edits", boom)
    r = _put(env, owner, {"stt_endpointing_ms": 300})
    assert r.status_code == 500 and r.json() == {"detail": {"code": "write_failed"}}
    assert str(env.path) not in r.text and "space" not in r.text
    assert [row.outcome for row in _writes(db_engine)] == ["applied", "write_failed"]


def test_r4_a_428_or_a_missing_file_does_not_use_up_the_put_slot(env, owner, monkeypatch):
    monkeypatch.setattr(config_routes, "RATE_LIMIT_S", 5.0)
    monkeypatch.setattr(config_routes, "_clock", lambda: 100.0)
    assert env.client.put(PUT, json={"stt_endpointing_ms": 0}, headers=owner).status_code == 428
    etag = _etag(env, owner)
    env.path.unlink()
    assert _put(env, owner, {"stt_endpointing_ms": 0}, etag=etag).status_code == 409
    env.path.write_text(BASE_CONFIG)
    assert _put(env, owner, {"stt_endpointing_ms": 0}, etag=_sha(env.path)).status_code == 200
    assert _put(env, owner, {"stt_endpointing_ms": 300}, etag=_sha(env.path)).status_code == 429


def test_c7_without_if_match_it_is_428(env, owner):
    r = env.client.put(PUT, json={"stt_endpointing_ms": 0}, headers=owner)
    assert r.status_code == 428 and r.json()["detail"] == {"code": "precondition_required"}


def test_c7_the_etag_header_form_is_accepted(env, owner):
    quoted = env.client.get(GET, headers=owner).headers["etag"]
    assert _put(env, owner, {"stt_endpointing_ms": 0}, etag=quoted).status_code == 200


def test_without_config_env_a_save_is_409_config_file_missing(env, owner):
    etag = _etag(env, owner)
    env.path.unlink()
    r = _put(env, owner, {"stt_endpointing_ms": 0}, etag=etag)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "config_file_missing"}


def test_a_config_env_that_does_not_validate_is_409_with_field_and_type_only(env, owner):
    env.path.write_text(BASE_CONFIG + f"STT_PROVIDER=nope\nTRANSCRIBER_TOKEN={NEW_STT}\n")
    r = env.client.get(GET, headers=owner)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "config_invalid"
    _no_leak(r.text)


def test_without_its_audit_row_nothing_is_written_and_nothing_restarts(env, owner, monkeypatch):
    from unittest.mock import AsyncMock

    from fogar_gateway.services.audit import AuditUnavailable

    monkeypatch.setattr(config_routes, "audit_required", AsyncMock(side_effect=AuditUnavailable))
    before = env.path.read_bytes()
    r = _put(env, owner, {"stt_endpointing_ms": 0})
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}
    assert env.path.read_bytes() == before
    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
    monkeypatch.setattr(supervisor, "restart", lambda kind: pytest.fail("restarted without a row"))
    assert env.client.post(RESTART, headers=owner).status_code == 503


def test_s6_the_server_never_touches_its_own_environment(env, owner, monkeypatch):
    import os

    class Spy(dict):
        armed = True  # pytest itself writes PYTEST_CURRENT_TEST at teardown

        def __setitem__(self, key, value):
            assert not self.armed, f"os.environ[{key!r}] written"
            super().__setitem__(key, value)

        def pop(self, *args):
            assert not self.armed, "os.environ.pop"
            return super().pop(*args)

    for name in ("_without_settings_env", "_own_errors"):  # the CLI's env-mutating paths
        monkeypatch.setattr(cfg, name, lambda *a, **k: pytest.fail("the server used a CLI-only env path"))
    before = dict(os.environ)
    spy = Spy(before)
    monkeypatch.setattr(os, "environ", spy)
    try:
        body = {"stt": {"provider": "fogar", "token": NEW_STT}, "stt_endpointing_ms": 300}
        assert env.client.post(VERIFY, json=body, headers=owner).status_code == 200
        assert _put(env, owner, body).status_code == 200
        monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
        monkeypatch.setattr(supervisor, "restart", lambda kind: True)
        assert env.client.post(RESTART, headers=owner).status_code == 202  # the config.env guard too
        assert dict(spy) == before
    finally:
        spy.armed = False


def test_s6_only_the_errors_of_the_changed_keys_count():
    assert cfg.isolated_errors({"STT_ENDPOINTING_MS": "150"}) == ["STT_ENDPOINTING_MS: value_error"]
    assert cfg.isolated_errors({"STT_ENDPOINTING_MS": "500", "STT_PROVIDER": "fogar"}) == []
    assert cfg.isolated_errors({"STT_PROVIDER": "nope"})[0].startswith("STT_PROVIDER: literal_error")


def test_secrets_keep_the_one_line_rule(env, owner):
    r = _put(env, owner, {"tts": {"provider": "fogar", "token": "a\nTTS_PROVIDER=off"}})
    assert r.status_code == 422 and r.json()["results"][0]["part"] == "tts"
    assert "TTS_PROVIDER=off" not in env.path.read_text()


def test_the_restart_guard_ignores_the_environment_and_reads_config_env(env, owner, monkeypatch):
    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
    monkeypatch.setattr(supervisor, "restart", lambda kind: True)
    monkeypatch.setenv("STT_PROVIDER", "nope")  # the service (systemd) would not inherit it
    assert env.client.post(RESTART, headers=owner).status_code == 202


def test_the_audit_keys_fit_the_column_in_chunks():
    chunks = config_routes._key_chunks(list(config_routes.VOICE_KEYS))
    assert len(chunks) == 2 and all(len(c) <= 128 for c in chunks)
    assert ",".join(chunks) == ",".join(config_routes.VOICE_KEYS)


def test_a_provider_off_is_only_written_when_chosen_and_needs_no_service(env, owner):
    r = _put(env, owner, {"tts": {"provider": "off"}})
    assert r.status_code == 200 and "TTS_PROVIDER=off" in env.path.read_text()
    assert env.probes.calls == []


# ---------------------------------------------------------------------------
# C8: no secret anywhere
# ---------------------------------------------------------------------------


def test_c8_no_sentinel_in_responses_logs_audit_or_state(env, owner, db_engine, caplog):
    caplog.set_level(logging.DEBUG)
    leak = verify.Verdict(False, "rejected", f"rechazó {NEW_STT} y {NEW_KEY}")  # a verifier that leaks
    env.probes.verdicts["stt"] = leak
    env.probes.verdicts["elevenlabs_stt"] = leak
    body = {"stt": {"provider": "fogar", "token": NEW_STT}, "tts": {"provider": "fogar", "token": NEW_TTS},
            "elevenlabs": {"api_key": NEW_KEY}}
    texts = []
    r = env.client.post(VERIFY, json=body, headers=owner)
    texts.append(r.text)
    assert r.json()["ok"] is False and "••••" in r.text  # the detail is scrubbed
    r = _put(env, owner, body)  # fails: 422
    assert r.status_code == 422
    texts.append(r.text)
    env.probes.verdicts.clear()
    r = _put(env, owner, body)  # passes
    assert r.status_code == 200
    texts.append(r.text)
    texts.append(env.client.get(GET, headers=owner).text)
    texts.append(env.client.get("/system/state", headers=owner).text)
    bad = env.client.put(PUT, json={"stt": {"provider": "fogar", "tokne": NEW_STT}},  # a typo: 422
                         headers={**owner, "If-Match": _etag(env, owner)})
    assert bad.status_code == 422
    texts.append(bad.text)
    texts.append(caplog.text)
    texts.append(" ".join(str(row.model_dump()) for row in _rows(db_engine)))
    _no_leak(*texts)
    assert OLD_STT not in "".join(texts) and OLD_TTS not in "".join(texts)


# ---------------------------------------------------------------------------
# D-UI6: the rate limit
# ---------------------------------------------------------------------------


def test_verify_is_limited_to_one_per_five_seconds_per_actor(env, owner, admin, monkeypatch):
    now = {"t": 100.0}
    monkeypatch.setattr(config_routes, "_clock", lambda: now["t"])
    monkeypatch.setattr(config_routes, "RATE_LIMIT_S", 5.0)
    assert env.client.post(VERIFY, json={}, headers=owner).status_code == 200
    r = env.client.post(VERIFY, json={}, headers=owner)
    assert r.status_code == 429 and r.json()["detail"] == {"code": "rate_limited"}
    assert r.headers["retry-after"] == "5"
    assert env.client.post(VERIFY, json={}, headers=admin).status_code == 200  # another actor
    now["t"] += 4.9
    assert env.client.post(VERIFY, json={}, headers=owner).status_code == 429
    now["t"] += 0.2
    assert env.client.post(VERIFY, json={}, headers=owner).status_code == 200
    # saving is its own bucket: «Check» then «Save» does not trip it
    assert _put(env, owner, {"stt_endpointing_ms": 0}).status_code == 200
    assert _put(env, owner, {"stt_endpointing_ms": 300}).status_code == 429


# ---------------------------------------------------------------------------
# C10: English names
# ---------------------------------------------------------------------------


def test_c10_routes_fields_and_values_are_english(env, owner):
    paths = {(m, r.path) for r in config_routes.router.routes for m in r.methods}
    assert paths == {("GET", "/system/config/voice"), ("POST", "/system/config/voice/verify"),
                     ("PUT", "/system/config/voice"), ("POST", "/system/restart")}
    view = env.client.get(GET, headers=owner).json()
    assert set(view) == {"stt", "tts", "stt_fallback", "stt_endpointing_ms", "elevenlabs",
                         "pending_restart", "etag"}
    assert set(view["stt"]) == {"provider", "url", "token_set", "partials"}
    assert set(view["elevenlabs"]) == {"api_key_set", "tts_voice"}
    result = env.client.post(VERIFY, json={"tts": {"provider": "off"}}, headers=owner).json()
    assert set(result) == {"ok", "results"} and set(result["results"][0]) == {"part", "ok", "reason", "detail"}
    assert {r["part"] for r in result["results"]} <= {
        "stt", "tts", "stt_fallback", "stt_endpointing_ms", "transcriber_partials", "elevenlabs"}
    assert all(k.isascii() for k in config_routes.VOICE_KEYS)


# ---------------------------------------------------------------------------
# C11: restart
# ---------------------------------------------------------------------------


@pytest.fixture
def restart_calls(monkeypatch):
    """Everything a restart could touch, replaced: no real systemctl, no real signal."""
    calls = SimpleNamespace(argv=[], signals=[])

    def run(argv, **kwargs):
        calls.argv.append((argv, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(supervisor, "subprocess", SimpleNamespace(run=run, TimeoutExpired=TimeoutError))
    monkeypatch.setattr(supervisor, "shutil", SimpleNamespace(which=lambda name: f"/usr/bin/{name}"))
    monkeypatch.setattr(supervisor, "os", SimpleNamespace(
        kill=lambda pid, sig: calls.signals.append((pid, sig)), getpid=lambda: 4242))
    return calls


def test_c11_systemd_restart_is_202_then_asks_systemctl(env, owner, restart_calls, monkeypatch, db_engine):
    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
    r = env.client.post(RESTART, headers=owner)
    assert r.status_code == 202 and r.json() == {"restarting": True, "supervisor": "systemd"}
    assert [argv for argv, _ in restart_calls.argv] == [
        ["/usr/bin/systemctl", "--user", "--no-block", "restart", "fogar-gateway.service"]]
    assert restart_calls.argv[0][1]["timeout"] == supervisor.SYSTEMCTL_TIMEOUT_S
    assert restart_calls.signals == []
    rows = _rows(db_engine, "system.restart")
    assert [(row.effect, row.outcome) for row in rows] == [("allow", "systemd")]


def test_c11_docker_restart_signals_itself_with_sigterm(env, owner, restart_calls, monkeypatch):
    import signal

    monkeypatch.setattr(supervisor, "detect", lambda: "docker")
    r = env.client.post(RESTART, headers=owner)
    assert r.status_code == 202 and r.json()["supervisor"] == "docker"
    assert restart_calls.signals == [(4242, signal.SIGTERM)] and restart_calls.argv == []


def test_c11_without_a_supervisor_it_is_409_restart_unsupported(env, owner, restart_calls, monkeypatch, db_engine):
    monkeypatch.setattr(supervisor, "detect", lambda: None)
    r = env.client.post(RESTART, headers=owner)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "restart_unsupported"}
    assert restart_calls.argv == [] and restart_calls.signals == [] and _rows(db_engine, "system.restart") == []


def test_c11_it_never_restarts_into_a_config_that_would_not_start(env, owner, restart_calls, monkeypatch):
    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
    env.path.write_text(BASE_CONFIG + "STT_PROVIDER=nope\n")
    r = env.client.post(RESTART, headers=owner)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "config_invalid"}
    assert restart_calls.argv == [] and restart_calls.signals == []


def _fake_supervisor(monkeypatch, works: bool):
    asked = []
    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
    monkeypatch.setattr(supervisor, "restart", lambda kind: (asked.append(kind), works)[1])
    return asked


def test_s3_a_second_restart_while_one_is_in_progress_is_409(env, owner, admin, monkeypatch):
    asked = _fake_supervisor(monkeypatch, works=True)  # the process is about to go away
    assert env.client.post(RESTART, headers=owner).status_code == 202
    r = env.client.post(RESTART, headers=admin)  # another actor: the guard is global
    assert r.status_code == 409 and r.json()["detail"] == {"code": "restart_in_progress"}
    assert asked == ["systemd"]


def test_s3_the_flag_is_set_before_the_audit_row_so_a_concurrent_call_sees_it(env, owner, monkeypatch):
    from fogar_gateway.services.audit import AuditUnavailable

    _fake_supervisor(monkeypatch, works=True)
    state = env.client.app.state.config_state
    seen = []

    async def failing_audit(*args, **kwargs):
        seen.append(state.restarting)  # what a second request would find while this one awaits
        raise AuditUnavailable

    monkeypatch.setattr(config_routes, "audit_required", failing_audit)
    assert env.client.post(RESTART, headers=owner).status_code == 503
    assert seen == [True] and state.restarting is False  # a failed audit frees it


def test_a_restart_that_raises_frees_the_flag(env, owner, monkeypatch):
    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")

    def boom(kind):
        raise RuntimeError("systemctl vanished")

    monkeypatch.setattr(supervisor, "restart", boom)
    try:
        env.client.post(RESTART, headers=owner)
    except RuntimeError:
        pass  # the TestClient re-raises what the background task raised
    assert env.client.app.state.config_state.restarting is False


def test_a_restart_the_supervisor_dropped_stops_blocking_after_a_while(env, owner, monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(config_routes, "_clock", lambda: now["t"])
    asked = _fake_supervisor(monkeypatch, works=True)  # accepted, but the process never went away
    assert env.client.post(RESTART, headers=owner).status_code == 202
    now["t"] += 30
    assert env.client.post(RESTART, headers=owner).status_code == 409
    now["t"] += config_routes.RESTART_STALE_S
    assert env.client.post(RESTART, headers=owner).status_code == 202
    assert asked == ["systemd", "systemd"]


def test_docker_restarts_without_judging_a_config_env(env, owner, monkeypatch):
    monkeypatch.setattr(supervisor, "detect", lambda: "docker")
    monkeypatch.setattr(supervisor, "restart", lambda kind: True)
    monkeypatch.setattr(config_routes.cfg, "problems",
                        lambda **kw: pytest.fail("Docker runs on its environment, not config.env"))
    assert env.client.post(RESTART, headers=owner).status_code == 202


def test_s3_accepted_restarts_are_at_least_15_seconds_apart(env, owner, admin, monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(config_routes, "_clock", lambda: now["t"])
    monkeypatch.setattr(config_routes, "RESTART_GAP_S", 15.0)
    asked = _fake_supervisor(monkeypatch, works=False)  # the request went nowhere: nothing in progress
    assert env.client.post(RESTART, headers=owner).status_code == 202
    now["t"] += 14.5
    r = env.client.post(RESTART, headers=admin)  # not per actor
    assert r.status_code == 429 and r.headers["retry-after"] == "1"
    now["t"] += 0.5
    assert env.client.post(RESTART, headers=admin).status_code == 202
    assert asked == ["systemd", "systemd"]
