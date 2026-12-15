import { describe, expect, it } from 'vitest'
import { providerLabel } from './labels'

describe('providerLabel', () => {
  it('fogar is the transcriber for STT and the speaker for TTS', () => {
    expect(providerLabel('stt', 'fogar')).toBe('Fogar Transcriber')
    expect(providerLabel('tts', 'fogar')).toBe('Fogar Speaker')
  })

  it('the other providers do not depend on the kind', () => {
    for (const kind of ['stt', 'tts']) {
      expect(providerLabel(kind, 'elevenlabs')).toBe('ElevenLabs')
      expect(providerLabel(kind, 'off')).toBe('Desactivado')
    }
  })

  it('an unknown kind keeps the generic name; an unknown provider, its value', () => {
    expect(providerLabel('orchestrator', 'fogar')).toBe('Fogar')
    expect(providerLabel('stt', 'nuevo')).toBe('nuevo')
    expect(providerLabel('stt', 'constructor')).toBe('constructor')
  })
})
