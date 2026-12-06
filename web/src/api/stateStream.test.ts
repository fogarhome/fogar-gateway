import { afterEach, describe, expect, it, vi } from 'vitest'
import { createSseParser, openStateStream } from './stateStream'

function collect(chunks: string[]): string[] {
  const out: string[] = []
  const parse = createSseParser((data) => out.push(data))
  chunks.forEach(parse)
  return out
}

describe('createSseParser', () => {
  it('entrega cada evento completo', () => {
    expect(collect(['data: {"a":1}\n\ndata: {"a":2}\n\n'])).toEqual(['{"a":1}', '{"a":2}'])
  })

  it('aguanta un evento partido entre trozos', () => {
    expect(collect(['data: {"a"', ':1}\n', '\n'])).toEqual(['{"a":1}'])
  })

  it('aguanta saltos de línea \\r\\n', () => {
    expect(collect(['data: x\r\n\r\n'])).toEqual(['x'])
  })

  it('une varias líneas data del mismo evento', () => {
    expect(collect(['data: uno\ndata: dos\n\n'])).toEqual(['uno\ndos'])
  })

  it('ignora eventos sin data y no entrega uno a medias', () => {
    expect(collect([': latido\n\n', 'data: a medias'])).toEqual([])
  })
})

describe('openStateStream', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('en el 401 quita el listener de visibilidad antes de avisar', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ status: 401, ok: false, body: null }))
    const remove = vi.spyOn(document, 'removeEventListener')
    let removedBeforeNotice = false
    const onUnauthorized = vi.fn(() => {
      removedBeforeNotice = remove.mock.calls.some(([type]) => type === 'visibilitychange')
    })
    openStateStream({ token: 't', onState: vi.fn(), onConnection: vi.fn(), onUnauthorized })
    await vi.waitFor(() => expect(onUnauthorized).toHaveBeenCalledTimes(1))
    expect(removedBeforeNotice).toBe(true)
  })
})
