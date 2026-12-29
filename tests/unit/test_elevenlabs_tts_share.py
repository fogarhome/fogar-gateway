"""Las síntesis de ElevenLabs se reparten: un aparato tiene como mucho MAX_STREAMS_PER_CLIENT a la
vez y los demás siguen teniendo voz aunque él pida de sobra. ElevenLabs falso del repo en el
loopback."""

import asyncio

from fogar_gateway.services.speech.elevenlabs import tts as tts_mod
from fogar_gateway.services.speech.elevenlabs.tts import ElevenLabsTtsProvider
from tests.unit.test_elevenlabs_tts import VOICE, fake, make_settings  # noqa: F401 — fixture


async def test_one_device_cannot_take_every_tts_slot(fake):  # noqa: F811 — la fixture
    p = ElevenLabsTtsProvider(make_settings(fake.url))
    mine = [await p.connect(VOICE, 1.0, "tele") for _ in range(tts_mod.MAX_STREAMS)]
    other = await p.connect(VOICE, 1.0, "altavoz-de-otra-persona")
    try:
        assert other is not None, "un solo aparato se quedó con todas las síntesis"
        assert sum(s is not None for s in mine) == tts_mod.MAX_STREAMS_PER_CLIENT
        # Al cerrar una, ese aparato vuelve a tener plaza.
        first = next(s for s in mine if s is not None)
        await first.close()
        mine.remove(first)
        await asyncio.sleep(0)
        again = await p.connect(VOICE, 1.0, "tele")
        assert again is not None
        mine.append(again)
    finally:
        await asyncio.gather(*(s.close() for s in [*mine, other] if s is not None))
