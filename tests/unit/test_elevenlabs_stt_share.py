"""Las plazas de STT de ElevenLabs se reparten: una persona (con todos sus aparatos) o un aparato
del hogar ocupa como mucho MAX_SESSIONS_PER_OWNER, y el resto de la casa sigue teniendo voz.
ElevenLabs falso del repo en el loopback."""

import asyncio

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.speech.elevenlabs import stt as stt_mod
from fogar_gateway.services.speech.elevenlabs.stt import ElevenLabsSttProvider
from fogar_gateway.services.speech.ports import SttParams
from tests.unit.test_elevenlabs_stt import Rec, frame, make_settings, start_fake

BUSY = ("busy", "provider_capacity")


def _open(provider, rec: Rec, cid: str, user_id: str | None = None):
    s = provider.open_session(client=Client(id=cid, key_hash="k", is_active=True, user_id=user_id),
                              params=SttParams(language="es", vad_threshold=0.0),
                              callbacks=rec.callbacks())
    s.on_state_change = rec.states.append
    return s


@pytest.mark.timeout(60)
async def test_one_person_cannot_take_every_stt_slot(monkeypatch):
    monkeypatch.setattr(stt_mod, "DRAIN_S", 0.2)
    fake = await start_fake()
    provider = ElevenLabsSttProvider(make_settings(fake.url))
    sessions, tasks, recs = [], [], []

    async def speak(cid: str, user_id: str | None) -> Rec:
        rec = Rec()
        s = _open(provider, rec, cid, user_id)
        await s.start()
        tasks.append(asyncio.create_task(s.run()))
        sessions.append(s)
        await s.send_audio(frame())
        recs.append(rec)
        return rec

    try:
        # Una persona con dos aparatos abre sesiones de sobra: solo las primeras tienen plaza.
        for i in range(stt_mod.MAX_SESSIONS):
            await speak(f"movil-{i % 2}", "miembro")
        busy = [r for r in recs if BUSY in r.statuses]
        assert busy, "una sola persona se quedó con todas las plazas"
        assert len(busy) == stt_mod.MAX_SESSIONS - stt_mod.MAX_SESSIONS_PER_OWNER
        other = await speak("movil-otra", "otra-persona")
        household = await speak("salon", None)
        assert BUSY not in other.statuses and BUSY not in household.statuses
    finally:
        await asyncio.gather(*(s.close() for s in sessions), return_exceptions=True)
        await asyncio.gather(*tasks, return_exceptions=True)
        await fake.stop()
