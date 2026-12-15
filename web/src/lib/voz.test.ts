import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/api/http'
import type { VoiceConfig } from '@/api/voice'
import { applyChanges, buildUpdate, endpointingError, formFrom, formProblems, isCode, restartError, resultText, secureTransport, turnsOff, urlError, voiceError, waitForRestart } from './voz'

const saved = (p: Partial<VoiceConfig> = {}): VoiceConfig => ({
  stt: { provider: 'fogar', url: '127.0.0.1:8003', token_set: true, partials: true },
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
    const back = saved({ stt: { provider: 'elevenlabs', url: '127.0.0.1:8003', token_set: true, partials: true } })
    expect(buildUpdate(back, { ...formFrom(back), sttProvider: 'fogar' }, true)).toEqual({ stt: { provider: 'fogar' } })
  })

  it('the fallback only counts on top of the Fogar STT', () => {
    expect(buildUpdate(base, { ...formFrom(base), fallback: true }, true)).toEqual({ stt_fallback: 'elevenlabs' })
    expect(buildUpdate(base, { ...formFrom(base), fallback: true, sttProvider: 'elevenlabs' }, true)).toEqual({ stt: { provider: 'elevenlabs' } })
  })

  it('live captions are sent only when changed and only with the Fogar STT', () => {
    expect(buildUpdate(base, { ...formFrom(base), partials: false }, true)).toEqual({ transcriber_partials: false })
    expect(buildUpdate(base, { ...formFrom(base), partials: true }, true)).toEqual({})
    // moving away from Fogar: the field is not sent (the gateway would refuse it)
    expect(buildUpdate(base, { ...formFrom(base), partials: false, sttProvider: 'elevenlabs' }, true)).toEqual({ stt: { provider: 'elevenlabs' } })
    expect(buildUpdate(base, { ...formFrom(base), partials: false, sttProvider: 'off' }, true)).toEqual({ stt: { provider: 'off' } })
    // coming back to Fogar with the saved STT elsewhere: sent together with the provider
    const away = saved({ stt: { provider: 'elevenlabs', url: '127.0.0.1:8003', token_set: true, partials: true } })
    expect(buildUpdate(away, { ...formFrom(away), sttProvider: 'fogar', partials: false }, true)).toEqual({ stt: { provider: 'fogar' }, transcriber_partials: false })
    expect(buildUpdate(away, formFrom(away), true)).toEqual({})
    // it is not a secret: sent without a secure transport too
    expect(buildUpdate(base, { ...formFrom(base), partials: false }, false)).toEqual({ transcriber_partials: false })
  })

  it('formFrom reads it and applyChanges keeps the edit over a reload', () => {
    expect(formFrom(saved({ stt: { provider: 'fogar', url: 'x:1', token_set: false, partials: false } })).partials).toBe(false)
    expect(applyChanges(formFrom(base), { transcriber_partials: false }).partials).toBe(false)
  })

  it('endpointing and ElevenLabs', () => {
    const form = { ...formFrom(base), endpointing: '0', elevenlabsKey: 'K', elevenlabsVoice: 'voz-2' }
    expect(buildUpdate(base, form, true)).toEqual({ stt_endpointing_ms: 0, elevenlabs: { api_key: 'K', tts_voice: 'voz-2' } })
    expect(buildUpdate(base, { ...formFrom(base), endpointing: '5' }, true)).toEqual({}) // invalid: not sent
    expect(buildUpdate(base, { ...formFrom(base), elevenlabsVoice: ' ' }, true)).toEqual({}) // cannot be emptied
  })

  it('a key is trimmed; a blank one counts as not typed', () => {
    const form = { ...formFrom(base), sttToken: '  S3CR3T\n', elevenlabsKey: ' K ' }
    expect(buildUpdate(base, form, true)).toEqual({ stt: { provider: 'fogar', token: 'S3CR3T' }, elevenlabs: { api_key: 'K' } })
    expect(buildUpdate(base, { ...formFrom(base), sttToken: '   ', ttsToken: '\n', elevenlabsKey: ' ' }, true)).toEqual({})
  })

  it('the pause counts for nothing while the transcription is off', () => {
    expect(buildUpdate(base, { ...formFrom(base), sttProvider: 'off', endpointing: '0' }, true)).toEqual({ stt: { provider: 'off' } })
    expect(formProblems({ ...formFrom(base), sttProvider: 'off', endpointing: '7' })).toEqual({})
    expect(formProblems({ ...formFrom(base), endpointing: '7' })).toHaveProperty('endpointing')
  })

  it('applyChanges keeps the edits on top of another form and never touches a key', () => {
    const edited = { ...formFrom(base), sttProvider: 'fogar' as const, sttUrl: 'otra:1', ttsProvider: 'off' as const, fallback: true, endpointing: '500', elevenlabsVoice: 'voz-2', sttToken: 'S3CR3T' }
    const update = buildUpdate(base, edited, true)
    const reloaded = formFrom(saved({ stt_endpointing_ms: 2000, elevenlabs: { api_key_set: true, tts_voice: 'voz-9' } }))
    expect(applyChanges(reloaded, update)).toEqual({ ...reloaded, sttUrl: 'otra:1', ttsProvider: 'off', fallback: true, endpointing: '500', elevenlabsVoice: 'voz-2' })
    expect(applyChanges(reloaded, {})).toEqual(reloaded)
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
    expect(voiceError(e(409, 'config_changed', { code: 'config_changed' }))).toBe(
      'Alguien cambió la configuración mientras editabas: la he recargado y he mantenido tus cambios; revísalos y guarda otra vez.',
    )
    expect(voiceError(e(429, 'rate_limited', { code: 'rate_limited' }))).toContain('Espera unos 5 segundos')
    expect(restartError(e(429, 'rate_limited', { code: 'rate_limited' }))).toBe('Espera unos segundos antes de volver a reiniciar.')
    expect(restartError(e(409, 'restart_unsupported', { code: 'restart_unsupported' }))).toContain('fogar-gw restart')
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

  it('stops and throws on a 401: the session is gone', async () => {
    const read = vi.fn<() => Promise<VoiceConfig>>().mockRejectedValueOnce(new ApiError('network', 0, 'x')).mockRejectedValue(new ApiError('unauthorized', 401, 'x'))
    await expect(waitForRestart(read, clock())).rejects.toMatchObject({ status: 401 })
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('stops when the screen is gone', async () => {
    const read = vi.fn<() => Promise<VoiceConfig>>().mockRejectedValue(new Error('x'))
    expect(await waitForRestart(read, { ...clock(), cancelled: () => true })).toBeNull()
    expect(read).not.toHaveBeenCalled()
  })
})
