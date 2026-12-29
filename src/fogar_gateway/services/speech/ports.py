"""Puertos de la capa de proveedores de voz.

Describen el comportamiento del gateway, no el transporte: STT = un flujo por sesión de
audio, TTS = una síntesis por turno. Cada adaptador decide cómo lo implementa.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus

# `on_incomplete` reason (and client warning code): the utterance in flight was cut and no final
# will come for it. Any other reason is a truncated final, reported just before that final.
PHRASE_INTERRUPTED = "phrase_interrupted"


@dataclass(frozen=True)
class SttCapabilities:
    warmup_s: float  # retraso típico del primer resultado tras abrir upstream


@dataclass(frozen=True)
class Replacement:
    """A replacement rule for the transcriber's `start.replacements`: `id` is `r<db id>`."""

    id: str
    from_text: str
    to_text: str


@dataclass(frozen=True)
class SttParams:
    language: str  # ClientConfig.stt_language
    vad_threshold: float  # ClientConfig.stt_vad_thold; only fogar v1 uses it
    endpointing_ms: int | None = None  # server-side end of utterance after this pause; fogar v2
    # Personal data (never logged), only the fogar adapter sends them; the others ignore them.
    vocabulary: tuple[str, ...] = ()  # start.vocabulary: terms to expect, most important first
    replacements: tuple[Replacement, ...] = ()  # start.replacements


@dataclass(frozen=True)
class SttCallbacks:
    on_transcription: Callable[[str, bool], Awaitable[None]]  # (text, is_final)
    on_warning: Callable[[str, str | None], Awaitable[None]]  # (code, message)
    on_status: Callable[[str, str | None], Awaitable[None]]  # ("busy"|"ok", reason)
    on_incomplete: Callable[[str | None], Awaitable[None]]  # lost/truncated text: fogar, ElevenLabs
    # Ids of the rules that changed a final's text, called just before that final's
    # `on_transcription` and only when there are some (only fogar reports them).
    on_applied: Callable[[tuple[str, ...]], Awaitable[None]] | None = None
    # Called just before a final that the server ended by itself (endpointing, silence timeout)
    # and that therefore does not answer the client's `send_end` (#599). Only fogar reports it;
    # a provider that never calls it answers `send_end` with whatever final comes first.
    on_server_ended: Callable[[], Awaitable[None]] | None = None
    # Called whenever nothing sent so far can still bring a final: no audio left to commit, every
    # commit answered, no speech since the last final. After `send_end` it means no final answers
    # it, so the caller need not wait for one. Only ElevenLabs reports it (fogar answers every
    # `send_end` with a final, empty if need be); it may come before `send_end` too.
    on_settled: Callable[[], Awaitable[None]] | None = None


class SttSession(Protocol):
    """Una por sesión de audio."""

    state: ConnectionState
    on_state_change: Callable[[ConnectionState], None] | None
    @property
    def last_transcript_at(self) -> float | None: ...  # monotonic; solo lectura
    # The session streams partials while speech is in progress. False (fogar with
    # TRANSCRIBER_PARTIALS=false): it only answers per chunk (confirmed text after a pause or the
    # 20 s cut), and the final at the end of the utterance.
    @property
    def partials(self) -> bool: ...
    # The server took the vocabulary and the rules (fogar's `ready.config` carries
    # `vocabulary_used` and `replacements_used`). False for ElevenLabs, off, a fallback that
    # picked ElevenLabs, or a fogar server too old to know them: G2 learns only from a True one.
    @property
    def vocabulary_supported(self) -> bool: ...
    # How many of the terms sent the server took (`ready.config.vocabulary_used`): the first
    # that many of the list, which is sent most important first. 0 when not `vocabulary_supported`.
    @property
    def vocabulary_used(self) -> int: ...

    async def start(self) -> None: ...  # nunca lanza
    async def send_audio(self, frame: bytes) -> None: ...  # Float32 LE 16 kHz mono
    async def send_end(self) -> None: ...  # fuerza el final de la frase en curso
    async def run(self) -> None: ...  # supervisa durante la vida de la sesión
    async def close(self) -> None: ...  # idempotente


class SpeechToTextProvider(Protocol):
    """Singleton de proceso."""

    name: str
    capabilities: SttCapabilities
    state: ConnectionState
    on_state_change: Callable[[ConnectionState], None] | None

    def open_session(
        self, *, client: Client, params: SttParams, callbacks: SttCallbacks
    ) -> SttSession: ...
    async def probe(self) -> bool: ...
    def status(self) -> ServiceStatus: ...
    async def start(self) -> None: ...
    async def aclose(self) -> None: ...


class TtsStream(Protocol):
    """Uno por turno."""

    @property
    def complete(self) -> bool: ...  # el proveedor dio la síntesis por terminada, sin cortarla

    async def send_text_chunk(self, text: str) -> None: ...
    async def end(self) -> None: ...
    def get_audio_stream(self) -> AsyncIterator[bytes]: ...  # PCM16 LE 24 kHz mono
    async def close(self) -> None: ...


class TextToSpeechProvider(Protocol):
    """Singleton de proceso."""

    name: str
    state: ConnectionState
    on_state_change: Callable[[ConnectionState], None] | None

    async def connect(
        self, voice: str | None, speed: float | None, client_id: str
    ) -> TtsStream | None: ...
    async def probe(self) -> bool: ...
    def status(self) -> ServiceStatus: ...
    def resolve_voice(self, configured: str | None) -> str | None: ...
    async def start(self) -> None: ...
    async def aclose(self) -> None: ...
