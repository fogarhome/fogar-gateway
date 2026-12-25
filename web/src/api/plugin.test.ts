import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { checkPlugin, getPlugin, installPlugin } from './plugin'

function reply(status: number, body: unknown) {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

describe('API del plugin Fogar (5.5)', () => {
  setActivePinia(createPinia())
  afterEach(() => vi.unstubAllGlobals())

  it('lee y comprueba en /system/orchestrator/plugin', async () => {
    const fetch = reply(200, { installed: null, available: [] })
    await getPlugin()
    await checkPlugin()
    expect(fetch.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      ['/system/orchestrator/plugin', undefined],
      ['/system/orchestrator/plugin/check', 'POST'],
    ])
  })

  it('instalar manda la versión con confirm: true y devuelve el trabajo', async () => {
    const job = { version: '0.3.0', status: 'installing', started_at: '2026-12-07T09:00:00+00:00' }
    const fetch = reply(202, { job })
    expect(await installPlugin('0.3.0')).toEqual(job)
    expect(fetch.mock.calls[0]![0]).toBe('/system/orchestrator/plugin/install')
    expect(fetch.mock.calls[0]![1]?.method).toBe('POST')
    expect(JSON.parse(String(fetch.mock.calls[0]![1]?.body))).toEqual({ version: '0.3.0', confirm: true })
    await installPlugin('0.3.0', true).catch(() => {}) // el cuerpo de la respuesta ya se leyó
    expect(JSON.parse(String(fetch.mock.calls[1]![1]?.body))).toEqual({ version: '0.3.0', confirm: true, accept_capabilities: true })
  })

  it('los errores llegan con su código estable', async () => {
    reply(409, { detail: { code: 'install_in_progress' } })
    await expect(installPlugin('0.3.0')).rejects.toMatchObject({ status: 409, message: 'install_in_progress' })
  })
})
