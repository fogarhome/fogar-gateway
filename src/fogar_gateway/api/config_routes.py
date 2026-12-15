"""
config_routes.py
~~~~~~~~~~~~~~~~
The gateway's voice settings from the dashboard (phase 1: voice only) and the restart that applies
them. Everything needs `home:admin` on the device plus the admin/owner role, or the machine
(`manage` actions); a member or a household device gets 403 `missing_scope`. Changing a provider
(STT/TTS/fallback) or an address needs the owner or the machine: an admin gets 403
`owner_required` (also from verify, which would connect to that address). A body with a secret
needs a secure transport (403 `insecure_transport`).

  GET  /system/config/voice          — saved values, never a secret (`*_set` booleans), `etag`
  POST /system/config/voice/verify   — check a proposed change against the real services, writes
                                       nothing (1 per 5 s per actor)
  PUT  /system/config/voice          — `If-Match: <etag>`; verify, and ONLY if all pass write
                                       config.env (the same validation and atomic write as
                                       `fogar-gw config set`); `pending_restart: true`
  POST /system/restart               — 202; ask the supervisor (systemd or Docker) to restart

The body of verify and PUT mirrors the voice part of `fogar-gw onboard --answers`:

  {"stt": {"provider": "fogar", "url": "127.0.0.1:8003", "token": "…"},   # or "elevenlabs" / "off"
   "tts": {"provider": "fogar", "url": "127.0.0.1:8005", "token": "…"},
   "stt_fallback": "elevenlabs" | "off", "stt_endpointing_ms": 1000,
   "transcriber_partials": false,                                           # live captions (STT fogar)
   "elevenlabs": {"api_key": "…", "tts_voice": "…"}}

Every field is optional and an omitted one keeps what is saved: a secret that is not sent is the
saved one. The one ElevenLabs key is shared by STT and TTS, so it lives in `elevenlabs` and not
inside `stt`/`tts`.

Secrets never leave: not in a response, a log line, an audit row or an error. They arrive in the
body, which no log of this app records, and `Verdict` details are scrubbed of them anyway. The
audit records which KEYS changed, never a value.

`transcriber_partials` (`TRANSCRIBER_PARTIALS`, a strict boolean; GET shows it as `stt.partials`) is
not an owner key: an admin changes it too, and it needs no probe. It only means something with the
Fogar STT, so a body that sets it while the proposed STT is not `fogar` is `invalid` for that part;
a saved value never blocks other saves.

To add a voice setting: its key in `VOICE_KEYS` and `_PART`, its
field in `VoiceUpdate`, its line in `_merge` and in `_view`.
"""

import asyncio
import hashlib
import ipaddress
import logging
import math
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Annotated, Any, Final, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.background import BackgroundTask

from fogar_gateway import paths
from fogar_gateway.api.deps import current_actor, gate, require_scope
from fogar_gateway.cli import config as cfg
from fogar_gateway.cli import verify
from fogar_gateway.cli.api import ApiError
from fogar_gateway.core.startup_checks import SpeechConfigError, check_speech_settings
from fogar_gateway.services import supervisor
from fogar_gateway.services.audit import audit, audit_required
from fogar_gateway.services.auth import login_transport_ok
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, Resource, safe_authorize
from fogar_gateway.services.scopes import HOME_READ

logger = logging.getLogger(__name__)

# `home:read` is the channel gate, as for the rest of /system; the action decides (`manage`).
router = APIRouter(prefix="/system", dependencies=[Depends(require_scope(HOME_READ))])

STT_PROVIDER: Final = "STT_PROVIDER"
TTS_PROVIDER: Final = "TTS_PROVIDER"
ELEVENLABS_KEY: Final = "ELEVENLABS_API_KEY"
ELEVENLABS_VOICE: Final = "ELEVENLABS_TTS_DEFAULT_VOICE"
FALLBACK: Final = "STT_FALLBACK"
ENDPOINTING: Final = "STT_ENDPOINTING_MS"
PARTIALS: Final = "TRANSCRIBER_PARTIALS"
# kind -> (provider, address, secret) setting names
KINDS: Final = {
    "stt": (STT_PROVIDER, "TRANSCRIBER_WS_URL", "TRANSCRIBER_TOKEN"),
    "tts": (TTS_PROVIDER, "TTS_WS_URL", "TTS_TOKEN"),
}
# Setting -> the `part` of a result it belongs to.
_PART: Final = {
    STT_PROVIDER: "stt", "TRANSCRIBER_WS_URL": "stt", "TRANSCRIBER_TOKEN": "stt",
    TTS_PROVIDER: "tts", "TTS_WS_URL": "tts", "TTS_TOKEN": "tts",
    FALLBACK: "stt_fallback", ENDPOINTING: "stt_endpointing_ms", PARTIALS: "transcriber_partials",
    ELEVENLABS_KEY: "elevenlabs", ELEVENLABS_VOICE: "elevenlabs",
}
VOICE_KEYS: Final = tuple(_PART)
# Where the voice goes (a provider, an address): the owner decides that, an admin changes the rest
# (secrets, the voice, endpointing). Provisional rule D-UI3b.
OWNER_KEYS: Final = (STT_PROVIDER, TTS_PROVIDER, FALLBACK, "TRANSCRIBER_WS_URL", "TTS_WS_URL")

RATE_LIMIT_S: Final = 5.0  # one verify (and one save) per actor in this time
RESTART_DELAY_S: Final = 1.0  # lets the 202 reach the dashboard before the process goes away
RESTART_GAP_S: Final = 15.0  # between two accepted restarts, whoever asks (a restart cuts every session)
# An accepted restart that has not taken the process down by then never will (the supervisor
# dropped it): the flag stops blocking new ones.
RESTART_STALE_S: Final = 60.0
_TARGET_MAX: Final = 128  # width of an audit text column (`services/audit.py`)
_METADATA_V6: Final = ipaddress.ip_address("fd00:ec2::254")  # AWS IPv6 instance metadata
_clock: Callable[[], float] = time.monotonic  # swappable in tests

_SPEECH_ERRORS: Final = {
    ELEVENLABS_KEY: ("elevenlabs", "Falta la clave de ElevenLabs."),
    ELEVENLABS_VOICE: ("elevenlabs", "Falta la voz de ElevenLabs para el TTS."),
    "ELEVENLABS_TTS_MODEL": (
        "tts", "El modelo de ElevenLabs configurado para el TTS no es compatible: cámbialo con "
        "`fogar-gw config set ELEVENLABS_TTS_MODEL`."),
}


@dataclass
class ConfigState:
    """Per process (`app.state.config_state`, built by the lifespan)."""

    started_hash: str | None = field(default_factory=lambda: file_hash())
    last_call: dict[tuple[str, str], float] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    restarting: bool = False  # a restart was accepted: the process is about to go away
    last_restart: float | None = None


def file_hash() -> str | None:
    """sha256 of config.env's bytes (the `etag`, and what `pending_restart` compares); None if it
    does not exist or cannot be read."""
    try:
        return hashlib.sha256(paths.config_file().read_bytes()).hexdigest()
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Body
# ---------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Fogar(_Strict):
    provider: Literal["fogar"]
    url: str | None = Field(default=None, min_length=1, max_length=253)  # host:port
    token: str | None = Field(default=None, max_length=1024)  # "" = a service without a key


class _ElevenLabsService(_Strict):
    provider: Literal["elevenlabs"]


class _Off(_Strict):
    provider: Literal["off"]


_Service = Annotated[_Fogar | _ElevenLabsService | _Off, Field(discriminator="provider")]


class _ElevenLabs(_Strict):
    api_key: str | None = Field(default=None, min_length=1, max_length=1024)
    tts_voice: str | None = Field(default=None, min_length=1, max_length=128)


class VoiceUpdate(_Strict):
    stt: _Service | None = None
    tts: _Service | None = None
    stt_fallback: Literal["elevenlabs", "off"] | None = None
    stt_endpointing_ms: int | None = Field(default=None, ge=0, le=10_000)
    transcriber_partials: bool | None = None
    elevenlabs: _ElevenLabs | None = None


# ---------------------------------------------------------------------------
# Saved values, proposed values, what changes
# ---------------------------------------------------------------------------


def _values(settings: Any) -> dict[str, str]:
    """The voice settings as plain strings (the form config.env stores)."""
    out = {}
    for key in VOICE_KEYS:
        raw = getattr(settings, key)
        if hasattr(raw, "get_secret_value"):
            raw = raw.get_secret_value()
        out[key] = "" if raw is None else str(raw).lower() if isinstance(raw, bool) else str(raw)
    return out


def _load() -> tuple[Any, dict[str, str]]:
    """What a restart would run with (config.env over the defaults, like `fogar-gw config show`).
    A config.env that does not validate answers 409 with the field and error type only."""
    settings, errors, _ = cfg.load()
    if errors:
        raise HTTPException(409, detail={"code": "config_invalid", "problems": errors})
    return settings, _values(settings)


def _merge(saved: dict[str, str], body: VoiceUpdate) -> dict[str, str]:
    """`saved` with what the body sets; whatever it omits (a secret included) stays saved."""
    proposed = dict(saved)
    for kind, service in (("stt", body.stt), ("tts", body.tts)):
        if service is None:
            continue
        provider_key, url_key, token_key = KINDS[kind]
        proposed[provider_key] = service.provider
        if isinstance(service, _Fogar):
            if service.url is not None:
                proposed[url_key] = service.url
            if service.token is not None:
                proposed[token_key] = service.token
    if body.stt_fallback is not None:
        proposed[FALLBACK] = body.stt_fallback
    if body.stt_endpointing_ms is not None:
        proposed[ENDPOINTING] = str(body.stt_endpointing_ms)
    if body.transcriber_partials is not None:
        proposed[PARTIALS] = "true" if body.transcriber_partials else "false"
    if body.elevenlabs is not None:
        if body.elevenlabs.api_key is not None:
            proposed[ELEVENLABS_KEY] = body.elevenlabs.api_key
        if body.elevenlabs.tts_voice is not None:
            proposed[ELEVENLABS_VOICE] = body.elevenlabs.tts_voice
    # The fallback only exists on top of the Fogar STT. Only when the body touches the STT: a
    # stale saved fallback must not turn a secret rotation into a provider change.
    if body.stt is not None and proposed[STT_PROVIDER] != "fogar":
        proposed[FALLBACK] = "off"
    return proposed


def _hostname(url: str) -> str:
    try:
        return urlsplit(f"//{url}").hostname or ""
    except ValueError:
        return ""


def _host_port(url: str) -> str:
    """The `host:port` of an address and nothing else (no userinfo): what an audit row may hold."""
    try:
        port = urlsplit(f"//{url}").port
    except ValueError:
        port = None
    host = _hostname(url)
    host = f"[{host}]" if ":" in host else host
    return f"{host}:{port}" if port else host


def _has_userinfo(url: str) -> bool:
    """`user:pw@host:port`: credentials in an address would be stored and shown by GET."""
    try:
        parts = urlsplit(f"//{url}")
    except ValueError:
        return True
    return parts.username is not None or parts.password is not None


def _is_link_local(url: str) -> bool:
    """Link-local (169.254.0.0/16, fe80::/10) and the IPv6 cloud metadata address: never a voice
    service, and the usual target of a request forged through a probe. The forms the OS resolver
    accepts for an IPv4 address (decimal, hex) count too. shortcut: a NAME that resolves to one is
    not caught (no DNS lookup here); the verifiers connect to what the operator typed."""
    host = _hostname(url).split("%")[0]
    try:
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_link_local or ip == _METADATA_V6


def _result(part: str, ok: bool, reason: str, detail: str) -> dict[str, Any]:
    return {"part": part, "ok": ok, "reason": reason, "detail": detail}


def _invalid(part: str, detail: str) -> dict[str, Any]:
    return _result(part, False, "invalid", detail)


def _rules(settings: Any, saved: dict[str, str], proposed: dict[str, str],
           body: VoiceUpdate) -> list[dict[str, Any]]:
    """What is wrong with the proposal without asking any service: the value rules of
    `fogar-gw config set` for each key that changes, and what the gateway needs to start."""
    bad = []
    for key in VOICE_KEYS:
        if proposed[key] == saved[key]:
            continue
        try:  # isolated: this process's os.environ is never touched (secrets included)
            cfg.validate_value(key, proposed[key], isolated=True)
        except ApiError as e:  # field and error type, never the value
            bad.append(_invalid(_PART[key], e.message))
    for kind, (provider_key, url_key, _) in KINDS.items():  # config.env stores host:port
        if proposed[provider_key] == "fogar" and proposed[url_key] != saved[url_key] \
                and (verify.bad_url(proposed[url_key]) or _has_userinfo(proposed[url_key])):
            bad.append(_invalid(kind, f"La dirección del servicio de {kind.upper()} es host:puerto, sin ws://."))
    if body.stt_fallback == "elevenlabs":  # only what the body asks: a saved one never blocks others
        if proposed[STT_PROVIDER] != "fogar":
            bad.append(_invalid("stt_fallback", "La reserva a ElevenLabs solo vale con el STT de Fogar."))
        elif not proposed[ELEVENLABS_KEY].strip():
            bad.append(_invalid("stt_fallback", "La reserva a ElevenLabs necesita la clave de ElevenLabs."))
    if body.transcriber_partials is not None and proposed[STT_PROVIDER] != "fogar":
        bad.append(_invalid("transcriber_partials",
                            "Los subtítulos en vivo solo valen con el STT de Fogar Transcriber."))
    key = proposed[ELEVENLABS_KEY]
    merged = settings.model_copy(update={
        ELEVENLABS_KEY: SecretStr(key) if key else None,
        ELEVENLABS_VOICE: proposed[ELEVENLABS_VOICE] or None,
    })
    try:  # the gateway refuses to start with these (a startup failure, not a degraded service)
        check_speech_settings(merged, stt_provider=proposed[STT_PROVIDER],
                              tts_provider=proposed[TTS_PROVIDER])
    except SpeechConfigError as e:
        if e.setting in _SPEECH_ERRORS:
            bad.append(_invalid(*_SPEECH_ERRORS[e.setting]))
    return bad


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


async def _check(part: str, probe: Awaitable[verify.Verdict]) -> dict[str, Any]:
    try:
        verdict = await probe
    except Exception as e:  # noqa: BLE001 — frontier: the verifiers should not raise; never the text
        logger.debug("config verify %s: %s", part, type(e).__name__)
        return _result(part, False, "unreachable", "No se ha podido comprobar.")
    return _result(part, verdict.ok, verdict.reason, verdict.detail)


async def _verify(saved: dict[str, str], proposed: dict[str, str], body: VoiceUpdate,
                  record: Callable[[str], Awaitable[None]]) -> list[dict[str, Any]]:
    """Each part the body sends is checked with the real client (`cli/verify.py`, as the wizard
    does). A new ElevenLabs key is also checked for the other kind when that one already uses
    ElevenLabs (the gateway has a single key: it would start using it unverified), and at least
    once when nobody uses it yet (a fallback): a new key is never saved unchecked. `record` is
    awaited with `part:host:port` before each probe (the audit row of an outbound connection to an
    address the caller picked); a link-local or metadata address is never probed."""
    key = proposed[ELEVENLABS_KEY]
    key_is_new = key != saved[ELEVENLABS_KEY]
    probes: list[tuple[str, str, Callable[[], Awaitable[verify.Verdict]]]] = []  # part, target, call
    results: list[dict[str, Any]] = []
    addresses: list[str] = []
    for kind in ("stt", "tts"):
        provider_key, url_key, token_key = KINDS[kind]
        sent = getattr(body, kind) is not None
        provider = proposed[provider_key]
        service = getattr(body, kind)
        if provider == "fogar" and sent:
            if _is_link_local(proposed[url_key]):
                results.append(_invalid(kind, f"La dirección del servicio de {kind.upper()} no puede ser "
                                        "una dirección local de enlace ni de metadatos."))
                continue
            if isinstance(service, _Fogar) and service.url is not None \
                    and service.url != saved[url_key] and service.token is None:
                # A saved secret only ever goes to the address it was saved for.
                results.append(_result(
                    kind, False, "token_required_for_new_url",
                    f"Para una dirección nueva del servicio de {kind.upper()} envía también su "
                    "clave: la guardada solo se usa con su dirección."))
                continue
            fogar = verify.verify_fogar_stt if kind == "stt" else verify.verify_fogar_tts
            probes.append((kind, _host_port(proposed[url_key]),
                           partial(fogar, proposed[url_key], proposed[token_key])))
            addresses.append(proposed[url_key])
        elif provider == "elevenlabs" and (sent or key_is_new):
            probes.append((kind, "elevenlabs", partial(verify.verify_elevenlabs, kind, key)))
        elif provider == "off" and sent:
            what = "transcripción" if kind == "stt" else "voz"
            results.append(_result(kind, True, "ok", f"{kind.upper()} desactivado: sin él no hay {what}."))
    if key_is_new and "elevenlabs" not in (proposed[STT_PROVIDER], proposed[TTS_PROVIDER]):
        probes.append(("elevenlabs", "elevenlabs", partial(verify.verify_elevenlabs, "stt", key)))
    for part, target, _ in probes:
        await record(f"{part}:{target}")
    checked = await asyncio.gather(*(_check(part, call()) for part, _, call in probes))
    # The Verdict texts carry no secret; belt and braces for the ones this body sent. Only those: a
    # saved secret masked in a text that echoes a caller-chosen string would tell whether the string
    # contains it. For the same reason the address is not echoed back.
    for result in [*results, *checked]:
        for address in filter(None, addresses):
            result["detail"] = result["detail"].replace(f" en {address}", "").replace(address, "…")
        for secret in filter(None, _body_secrets(body)):
            result["detail"] = result["detail"].replace(secret, "••••")
    return sorted([*results, *checked], key=lambda r: r["part"])


async def _evaluate(settings: Any, saved: dict[str, str], body: VoiceUpdate,
                    record: Callable[[str], Awaitable[None]],
                    ) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """(the proposed values, the results): the rule failures alone if there are any (no point in
    calling services for a proposal that cannot be saved), else the verification."""
    proposed = _merge(saved, body)
    return proposed, _rules(settings, saved, proposed, body) \
        or await _verify(saved, proposed, body, record)


def _recorder(actor: Actor, decision: Decision) -> Callable[[str], Awaitable[None]]:
    async def record(target: str) -> None:
        await audit_required(actor, decision, resource_type="config", resource_id="voice",
                             outcome="verify", target=target)

    return record


# ---------------------------------------------------------------------------
# Plumbing
# ---------------------------------------------------------------------------


def _state(request: Request) -> ConfigState:
    state: ConfigState = request.app.state.config_state
    return state


async def _owner_for_where_the_voice_goes(actor: Actor, decision: Decision, saved: dict[str, str],
                                          body: VoiceUpdate) -> None:
    """403 `owner_required` (audited) when the body changes a provider or an address and the caller
    is not the owner or the machine. The same rule as the engine's for touching an owner
    (`authorize` with an owner resource), so there is one definition of «owner». Runs before any
    probe: an admin cannot make the gateway connect to an address of their choosing either."""
    proposed = _merge(saved, body)
    keys = [k for k in OWNER_KEYS if proposed[k] != saved[k]]
    if not keys:
        return
    verdict = safe_authorize(actor, ACTIONS[decision.action], Resource("device", "voice", owner=True))
    if verdict.effect == "allow":
        return
    await audit(actor, verdict, resource_type="config", resource_id="voice",
                outcome="owner_required", target=",".join(keys))
    raise HTTPException(403, detail="owner_required")


def _body_secrets(body: VoiceUpdate) -> tuple[str | None, ...]:
    """The secrets this body carries (None = not sent; "" = sent, a service without a key)."""
    return (getattr(body.stt, "token", None), getattr(body.tts, "token", None),
            getattr(body.elevenlabs, "api_key", None))


def _secrets_only_over_secure_transport(request: Request, body: VoiceUpdate) -> None:
    """A body that carries a secret travels where a login password may (`login_transport_ok`: HTTPS,
    this machine, the tailnet), not in clear over the LAN. A change without secrets works anywhere."""
    if any(s is not None for s in _body_secrets(body)) and not login_transport_ok(request):
        raise HTTPException(403, detail="insecure_transport")


def _throttle(state: ConfigState, actor: Actor, kind: str) -> None:
    """One call of `kind` per actor every RATE_LIMIT_S: each probe opens a connection (and
    ElevenLabs one with the key) to a service."""
    now = _clock()
    key = (kind, actor.device_id or actor.user_id or "machine")
    wait = RATE_LIMIT_S - (now - state.last_call.get(key, -math.inf))
    if wait > 0:
        raise HTTPException(429, detail={"code": "rate_limited"},
                            headers={"Retry-After": str(math.ceil(wait))})
    state.last_call[key] = now


def _same_etag(if_match: str, current: str | None) -> bool:
    return current is not None and if_match.strip().removeprefix("W/").strip('"') == current


def _config_changed() -> HTTPException:
    """config.env is not the file the client saw (`GET` again, then retry)."""
    return HTTPException(409, detail={"code": "config_changed"})


def _view(state: ConfigState, etag: str | None, values: dict[str, str]) -> dict[str, Any]:
    """The saved voice settings without a secret: only whether each one is set."""
    return {
        "stt": {"provider": values[STT_PROVIDER], "url": values["TRANSCRIBER_WS_URL"],
                "token_set": bool(values["TRANSCRIBER_TOKEN"]), "partials": values[PARTIALS] == "true"},
        "tts": {"provider": values[TTS_PROVIDER], "url": values["TTS_WS_URL"],
                "token_set": bool(values["TTS_TOKEN"])},
        "stt_fallback": values[FALLBACK],
        "stt_endpointing_ms": int(values[ENDPOINTING]),
        "elevenlabs": {"api_key_set": bool(values[ELEVENLABS_KEY]),
                       "tts_voice": values[ELEVENLABS_VOICE]},
        "pending_restart": state.started_hash != file_hash(),
        "etag": etag,
    }


def _reply(body: dict[str, Any], status: int = 200, etag: str | None = None) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if etag:
        headers["ETag"] = f'"{etag}"'
    return JSONResponse(body, status_code=status, headers=headers)


async def _audit_chunks(actor: Actor, decision: Decision, outcome: str, chunks: list[str]) -> None:
    """A failure row for every chunk of keys, like `applied`: the audit shows all of what was asked."""
    for chunk in chunks:
        await audit(actor, decision, resource_type="config", resource_id="voice",
                    outcome=outcome, target=chunk)


# Setting -> audit detail key (`services/audit.py: DETAIL_KEYS`) of the ones worth knowing the value of.
_DETAIL: Final = {STT_PROVIDER: "stt_provider", TTS_PROVIDER: "tts_provider", FALLBACK: "stt_fallback",
                  "TRANSCRIBER_WS_URL": "stt_address", "TTS_WS_URL": "tts_address"}


def _change_detail(saved: dict[str, str], proposed: dict[str, str]) -> dict[str, str]:
    """The new provider and `host:port` values that change: what a later look at the audit needs to
    know where the voice went. Never a secret (and an address without any userinfo)."""
    return {name: _host_port(proposed[key]) if key.endswith("_URL") else proposed[key]
            for key, name in _DETAIL.items() if proposed[key] != saved[key]}


def _key_chunks(keys: list[str]) -> list[str]:
    """The key names, comma-joined, in pieces that fit an audit column (so none is cut)."""
    chunks: list[str] = []
    current = ""
    for key in keys:
        if current and len(current) + 1 + len(key) > _TARGET_MAX:
            chunks.append(current)
            current = key
        else:
            current = f"{current},{key}" if current else key
    return [*chunks, current] if current else chunks


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/config/voice", dependencies=[gate("system.config.read")])
async def get_voice(request: Request) -> JSONResponse:
    etag = file_hash()  # before the values: a change in between makes a later PUT a 409, not a lost write
    _, values = _load()
    return _reply(_view(_state(request), etag, values), etag=etag)


@router.post("/config/voice/verify")
async def verify_voice(
    body: VoiceUpdate,
    request: Request,
    decision: Decision = gate("system.config.read"),  # reads and probes; writes nothing
    actor: Actor = Depends(current_actor),
) -> JSONResponse:
    _secrets_only_over_secure_transport(request, body)
    settings, saved = _load()
    await _owner_for_where_the_voice_goes(actor, decision, saved, body)
    _throttle(_state(request), actor, "verify")
    _, results = await _evaluate(settings, saved, body, _recorder(actor, decision))
    return _reply({"ok": all(r["ok"] for r in results), "results": results})


@router.put("/config/voice")
async def put_voice(
    body: VoiceUpdate,
    request: Request,
    if_match: Annotated[str | None, Header()] = None,
    decision: Decision = gate("system.config.write"),
    actor: Actor = Depends(current_actor),
) -> JSONResponse:
    state = _state(request)
    _secrets_only_over_secure_transport(request, body)
    if if_match is None:
        raise HTTPException(428, detail={"code": "precondition_required"})
    if not paths.config_file().is_file():  # Docker: the config lives in compose's .env
        raise HTTPException(409, detail={"code": "config_file_missing"})
    await _owner_for_where_the_voice_goes(actor, decision, _load()[1], body)
    _throttle(state, actor, "put")  # a request that cannot be saved does not use up the slot
    async with state.lock:  # one save at a time; a verification can take seconds
        if not _same_etag(if_match, file_hash()):
            raise _config_changed()
        settings, saved = _load()
        await _owner_for_where_the_voice_goes(actor, decision, saved, body)  # the file may have changed
        proposed, results = await _evaluate(settings, saved, body, _recorder(actor, decision))
        keys = [k for k in VOICE_KEYS if proposed[k] != saved[k]]
        chunks = _key_chunks(keys) or [""]
        if not all(r["ok"] for r in results):
            reasons = ",".join(f"{r['part']}:{r['reason']}" for r in results if not r["ok"])
            await _audit_chunks(actor, decision, f"verify_failed:{reasons}", chunks)
            return _reply({"ok": False, "results": results}, status=422)
        if not keys:
            etag = file_hash()
            return _reply({**_view(state, etag, saved), "changed": []}, etag=etag)
        # The etag is checked again (the verification above took time and the CLI may have saved
        # meanwhile) BEFORE the `applied` rows, so a late 409 leaves none; and nothing is written
        # without its rows.
        if not _same_etag(if_match, file_hash()):
            raise _config_changed()
        for n, chunk in enumerate(chunks):  # the new provider and addresses go on the first row
            await audit_required(actor, decision, resource_type="config", resource_id="voice",
                                 outcome="applied", target=chunk,
                                 detail=_change_detail(saved, proposed) if n == 0 else None)
        try:
            cfg.write_edits({k: proposed[k] for k in keys})
        except (ApiError, OSError) as e:
            await _audit_chunks(actor, decision, "write_failed", chunks)
            if isinstance(e, OSError):  # a full disk, a permission: never its text (it has the path)
                logger.error("config: voice settings not saved (%s)", type(e).__name__)
                raise HTTPException(500, detail={"code": "write_failed"}) from None
            return _reply({"ok": False, "results": [_invalid("config", e.message)]}, status=422)
        logger.info("config: voice settings saved keys=%s", ",".join(keys))
        etag = file_hash()
        _, values = _load()
        return _reply({**_view(state, etag, values), "changed": keys}, etag=etag)


async def _restart_later(state: ConfigState, kind: supervisor.Supervisor) -> None:
    asked = False
    try:
        await asyncio.sleep(RESTART_DELAY_S)
        asked = await asyncio.to_thread(supervisor.restart, kind)
    finally:
        if not asked:  # the supervisor was never asked: a retry is possible (after the gap)
            state.restarting = False


@router.post("/restart", status_code=202)
async def post_restart(
    request: Request,
    decision: Decision = gate("system.restart"),
    actor: Actor = Depends(current_actor),
) -> JSONResponse:
    """Ask the supervisor to restart the gateway, after this answer is sent: every open session
    and dictation is cut for a few seconds. Never restarts into a config.env the gateway would
    refuse to start with (it would not come back). Global, not per actor: one restart at a time
    (409 `restart_in_progress`) and RESTART_GAP_S between accepted ones (429)."""
    state = _state(request)
    kind = supervisor.detect()
    if kind is None:
        raise HTTPException(409, detail={"code": "restart_unsupported"})
    now = _clock()
    if state.restarting and state.last_restart is not None \
            and now - state.last_restart < RESTART_STALE_S:
        raise HTTPException(409, detail={"code": "restart_in_progress"})
    wait = RESTART_GAP_S - (now - state.last_restart) if state.last_restart is not None else 0.0
    if wait > 0:
        raise HTTPException(429, detail={"code": "rate_limited"},
                            headers={"Retry-After": str(math.ceil(wait))})
    # Docker runs on its environment, not on a config.env next to it: nothing to judge there.
    _, fatal = cfg.problems(isolated=True) if kind != "docker" else ([], [])
    if fatal:
        raise HTTPException(409, detail={"code": "config_invalid"})
    # No await between the checks above and this: a second call sees the flag at once.
    previous, state.restarting, state.last_restart = state.last_restart, True, now
    try:
        await audit_required(actor, decision, resource_type="gateway", outcome=kind)
    except BaseException:
        state.restarting, state.last_restart = False, previous
        raise
    return JSONResponse({"restarting": True, "supervisor": kind}, status_code=202,
                        background=BackgroundTask(_restart_later, state, kind))
