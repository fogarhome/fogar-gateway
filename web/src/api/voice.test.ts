import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { saveVoice, verifyVoice } from './voice'

function reply(status: number, body: unknown) {
  const fetch = vi.fn(async (..._args: unknown[]) => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const sent = (fetch: ReturnType<typeof reply>) => fetch.mock.calls[0] as unknown as [string, RequestInit]

describe('voice API', () => {
  setActivePinia(createPinia())
  afterEach(() => vi.unstubAllGlobals())

  const config = { stt: {}, tts: {}, stt_fallback: 'off', stt_endpointing_ms: 1000, elevenlabs: {}, pending_restart: true, etag: 'e2' }

  it('PUT carries If-Match with the etag and the body as given', async () => {
    const fetch = reply(200, { ...config, changed: ['STT_ENDPOINTING_MS'] })
    const r = await saveVoice({ stt_endpointing_ms: 0 }, 'e1')
    const [url, init] = sent(fetch)
    expect(url).toBe('/system/config/voice')
    expect(init.method).toBe('PUT')
    expect((init.headers as Record<string, string>)['If-Match']).toBe('"e1"')
    expect(JSON.parse(init.body as string)).toEqual({ stt_endpointing_ms: 0 })
    expect(r).toMatchObject({ kind: 'saved', changed: ['STT_ENDPOINTING_MS'], config: { etag: 'e2', pending_restart: true } })
    expect('changed' in (r as { config: object }).config).toBe(false)
  })

  it('422 has two shapes: our results and the framework\'s detail list', async () => {
    const results = [{ part: 'stt', ok: false, reason: 'rejected', detail: 'x' }]
    reply(422, { ok: false, results })
    expect(await saveVoice({}, 'e1')).toEqual({ kind: 'refused', results })
    reply(422, { detail: [{ loc: ['body', 'stt'], msg: 'bad', type: 'x' }] })
    expect(await saveVoice({}, 'e1')).toEqual({ kind: 'invalid' })
    reply(422, { detail: [] })
    expect(await verifyVoice({})).toEqual({ kind: 'invalid' })
  })

  it('verify: 200 with the results, ok or not', async () => {
    const results = [{ part: 'tts', ok: true, reason: 'ok', detail: 'bien' }]
    const fetch = reply(200, { ok: true, results })
    expect(await verifyVoice({ tts: { provider: 'off' } })).toEqual({ kind: 'results', ok: true, results })
    expect(sent(fetch)[0]).toBe('/system/config/voice/verify')
  })

  it('409 config_changed, 403 owner_required and 428 are errors with their code', async () => {
    reply(409, { detail: { code: 'config_changed' } })
    await expect(saveVoice({}, 'e1')).rejects.toMatchObject({ status: 409, message: 'config_changed' })
    reply(403, { detail: 'owner_required' })
    await expect(saveVoice({}, 'e1')).rejects.toMatchObject({ status: 403, message: 'owner_required' })
    reply(428, { detail: { code: 'precondition_required' } })
    await expect(saveVoice({}, 'e1')).rejects.toMatchObject({ status: 428, message: 'precondition_required' })
  })
})
