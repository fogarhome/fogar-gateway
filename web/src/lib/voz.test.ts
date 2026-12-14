import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/api/http'
import type { VoiceConfig } from '@/api/voice'
import { buildUpdate, endpointingError, formFrom, formProblems, isCode, resultText, secureTransport, turnsOff, urlError, voiceError, waitForRestart } from './voz'

const saved = (p: Partial<VoiceConfig> = {}): VoiceConfig => ({
  stt: { provider: 'fogar', url: '127.0.0.1:8003', token_set: true },
  tts: { provider: 'fogar', url: '127.0.0.1:8005', token_set: false },
  stt_fallback: 'off',
  stt_endpointing_ms: 1000,
  elevenlabs: { api_key_set: false, tts_voice: 'voz-1' },
  pending_restart: false,
  etag: 'abc',
  ...p,
})

describe('secureTransport', () => {
  it.each([
    ['https:', 'casa.local', true],
    ['http:', 'localhost', true],
    ['http:', '127.0.0.1', true],
    ['http:', '[::1]', true],
    ['http:', 'casa.tail1234.ts.net', true],
    ['http:', '100.64.0.1', true],
    ['http:', '100.127.9.9', true],
    ['http:', '100.128.0.1', false],
    ['http:', '100.63.0.1', false],
    ['http:', '192.168.1.5', false],
    ['http:', 'casa.local', false],
  ])('%s %s → %s', (protocol, hostname, ok) => expect(secureTransport({ protocol, hostname })).toBe(ok))
})

describe('field rules', () => {
  it('endpointing: 0 or 200–10000', () => {
    for (const ok of ['0', '200', '1000', '10000']) expect(endpointingError(ok)).toBeNull()
    for (const bad of ['', 'abc', '100', '199', '10001', '-5', '1.5', '1e3']) expect(endpointingError(bad)).not.toBeNull()
  })
  it('address: host:port, no scheme', () => {
    expect(urlError('127.0.0.1:8003')).toBeNull()
    expect(urlError(' ')).not.toBeNull()
    expect(urlError('ws://x:1')).toContain('sin ws://')
  })
})

describe('buildUpdate: only what changed', () => {
  const base = saved()
  it('nothing changed → {}', () => expect(buildUpdate(base, formFrom(base), true)).toEqual({}))

  it('a typed key goes with its service and nothing else', () => {
    const form = { ...formFrom(base), sttToken: 'S3CR3T' }
    expect(buildUpdate(base, form, true)).toEqual({ stt: { provider: 'fogar', token: 'S3CR3T' } })
  })

  it('an empty key is omitted (keep the saved one), also with a new address', () => {
    const form = { ...formFrom(base), sttUrl: 'otra:1' }
    expect(buildUpdate(base, form, true)).toEqual({ stt: { provider: 'fogar', url: 'otra:1' } })
  })

  it('without a secure transport no secret is sent', () => {
    const form = { ...formFrom(base), sttToken: 'S3CR3T', elevenlabsKey: 'K' }
    expect(buildUpdate(base, form, false)).toEqual({})
  })

  it('a provider change sends only the provider (the saved address and key stay)', () => {
    const form = { ...formFrom(base), sttProvider: 'elevenlabs' as const, ttsProvider: 'off' as const }
    expect(buildUpdate(base, form, true)).toEqual({ stt: { provider: 'elevenlabs' }, tts: { provider: 'off' } })
    const back = saved({ stt: { provider: 'elevenlabs', url: '127.0.0.1:8003', token_set: true } })
    expect(buildUpdate(back, { ...formFrom(back), sttProvider: 'fogar' }, true)).toEqual({ stt: { provider: 'fogar' } })
  })

  it('the fallback only counts on top of the Fogar STT', () => {
    expect(buildUpdate(base, { ...formFrom(base), fallback: true }, true)).toEqual({ stt_fallback: 'elevenlabs' })
    expect(buildUpdate(base, { ...formFrom(base), fallback: true, sttProvider: 'elevenlabs' }, true)).toEqual({ stt: { provider: 'elevenlabs' } })
  })

  it('endpointing and ElevenLabs', () => {
    const form = { ...formFrom(base), endpointing: '0', elevenlabsKey: 'K', elevenlabsVoice: 'voz-2' }
    expect(buildUpdate(base, form, true)).toEqual({ stt_endpointing_ms: 0, elevenlabs: { api_key: 'K', tts_voice: 'voz-2' } })
    expect(buildUpdate(base, { ...formFrom(base), endpointing: '5' }, true)).toEqual({}) // invalid: not sent
    expect(buildUpdate(base, { ...formFrom(base), elevenlabsVoice: ' ' }, true)).toEqual({}) // cannot be emptied
  })

  it('turnsOff lists only what was on', () => {
    const update = buildUpdate(base, { ...formFrom(base), sttProvider: 'off', ttsProvider: 'off' }, true)
    expect(turnsOff(base, update)).toEqual(['stt', 'tts'])
    const off = saved({ tts: { provider: 'off', url: '', token_set: false } })
    expect(turnsOff(off, buildUpdate(off, { ...formFrom(off), sttProvider: 'off' }, true))).toEqual(['stt'])
  })

  it('formProblems ignores the address of a service that is not Fogar', () => {
    const form = { ...formFrom(base), sttUrl: '', ttsProvider: 'off' as const, ttsUrl: 'ws://x', endpointing: '7' }
    expect(Object.keys(formProblems(form)).sort()).toEqual(['endpointing', 'sttUrl'])
    expect(Object.keys(formProblems({ ...form, sttProvider: 'off', endpointing: '1000' }))).toEqual([])
  })
})

describe('texts', () => {
  it('a result is its detail, else the reason in plain words', () => {
    expect(resultText({ part: 'stt', ok: true, reason: 'ok', detail: 'Todo bien' })).toBe('Todo bien')
    expect(resultText({ part: 'stt', ok: false, reason: 'rejected', detail: '' })).toBe('Rechazó la clave.')
    expect(resultText({ part: 'stt', ok: false, reason: 'nuevo', detail: '' })).toBe('No ha pasado la comprobación.')
  })

  it('errors by stable code, never the server text', () => {
    const e = (status: number, message: string, detail?: Record<string, unknown>) => new ApiError('server', status, message, detail)
    expect(voiceError(e(403, 'owner_required'))).toBe('Solo el dueño puede cambiar el servicio o la dirección.')
    expect(voiceError(e(403, 'insecure_transport'))).toContain('entra por HTTPS (fogar-gw access setup)')
    expect(voiceError(e(409, 'config_changed', { code: 'config_changed' }))).toContain('La he vuelto a cargar')
    expect(voiceError(e(429, 'rate_limited', { code: 'rate_limited' }))).toContain('Espera')
    expect(voiceError(e(409, 'restart_unsupported', { code: 'restart_unsupported' }))).toContain('fogar-gw restart')
    expect(voiceError(e(500, 'SECRETO'))).not.toContain('SECRETO')
    expect(voiceError(new ApiError('network', 0, 'x'))).toContain('No llego al gateway')
    expect(voiceError(new Error('x'))).toContain('No he podido')
    expect(isCode(e(409, 'config_changed', { code: 'config_changed' }), 'config_changed')).toBe(true)
  })
})

describe('waitForRestart', () => {
  const clock = () => {
    let t = 0
    return { now: () => t, sleep: async (ms: number) => void (t += ms) }
  }

  it('returns once it has gone down and come back', async () => {
    const read = vi
      .fn<() => Promise<VoiceConfig>>()
      .mockResolvedValueOnce(saved({ pending_restart: true })) // not yet down
      .mockRejectedValueOnce(new ApiError('network', 0, 'x'))
      .mockRejectedValueOnce(new ApiError('server', 503, 'x'))
      .mockResolvedValueOnce(saved({ pending_restart: true })) // came back
    const config = await waitForRestart(read, clock())
    expect(config).not.toBeNull()
    expect(read).toHaveBeenCalledTimes(4)
  })

  it('a gateway that restarted between two polls shows up as nothing pending', async () => {
    const read = vi.fn<() => Promise<VoiceConfig>>().mockResolvedValueOnce(saved({ pending_restart: true })).mockResolvedValueOnce(saved())
    expect((await waitForRestart(read, clock()))?.pending_restart).toBe(false)
  })

  it('gives up after the timeout', async () => {
    const read = vi.fn<() => Promise<VoiceConfig>>().mockResolvedValue(saved({ pending_restart: true }))
    expect(await waitForRestart(read, { ...clock(), timeoutMs: 5000 })).toBeNull()
    expect(read).toHaveBeenCalledTimes(5)
  })

  it('stops when the screen is gone', async () => {
    const read = vi.fn<() => Promise<VoiceConfig>>().mockRejectedValue(new Error('x'))
    expect(await waitForRestart(read, { ...clock(), cancelled: () => true })).toBeNull()
    expect(read).not.toHaveBeenCalled()
  })
})
