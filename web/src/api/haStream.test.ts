import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { followHaStream } from './haStream'

function stream(...chunks: string[]): Response {
  const enc = new TextEncoder()
  const body = new ReadableStream({
    start(c) {
      chunks.forEach((x) => c.enqueue(enc.encode(x)))
      c.close()
    },
  })
  return new Response(body, { status: 200 })
}
const flush = async () => {
  for (let i = 0; i < 20; i++) await Promise.resolve()
}

beforeEach(() => vi.useFakeTimers())
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('followHaStream', () => {
  it('reparte los eventos y manda el Bearer', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(stream('retry: 1000\n\n', 'data: {"type":"status","status":"ready"}\n\n', ': latido\n\n', 'data: {"type":"state","entity_id":"a.b","state":"on"}\n\n'))
      .mockReturnValue(new Promise(() => {}))
    vi.stubGlobal('fetch', fetchMock)
    const eventos: unknown[] = []
    const conexion: string[] = []
    const stop = followHaStream({ token: 't0k', onEvent: (e) => eventos.push(e), onConnection: (c) => conexion.push(c), onUnauthorized: vi.fn(), onForbidden: vi.fn() })
    await flush()
    expect(eventos).toEqual([
      { type: 'status', status: 'ready' },
      { type: 'state', entity_id: 'a.b', state: 'on' },
    ])
    expect(conexion).toContain('live')
    expect(fetchMock.mock.calls[0]![0]).toBe('/home/ha/stream')
    expect(fetchMock.mock.calls[0]![1].headers.Authorization).toBe('Bearer t0k')
    // fin normal del flujo: se reabre al momento
    expect(fetchMock).toHaveBeenCalledTimes(2)
    stop()
  })

  it('al reabrir manda el Last-Event-ID del último evento con id y avisa de cada conexión', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(stream('retry: 1000\n\n', 'data: {"type":"status","status":"ready"}\n\n', 'id: 41\ndata: {"type":"snapshot"}\n\n', 'id: 42\ndata: {"type":"state","entity_id":"a.b"}\n\n'))
      .mockResolvedValueOnce(stream('data: {"type":"status","status":"ready"}\n\n'))
      .mockReturnValue(new Promise(() => {}))
    vi.stubGlobal('fetch', fetchMock)
    const onOpen = vi.fn()
    const stop = followHaStream({ token: 't', onEvent: vi.fn(), onOpen, onConnection: vi.fn(), onUnauthorized: vi.fn(), onForbidden: vi.fn() })
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(fetchMock.mock.calls[0]![1].headers['Last-Event-ID']).toBeUndefined()
    expect(fetchMock.mock.calls[1]![1].headers['Last-Event-ID']).toBe('42')
    // una conexión sin ids (el gateway no tenía nada que reanudar) no olvida el último
    expect(fetchMock.mock.calls[2]![1].headers['Last-Event-ID']).toBe('42')
    expect(onOpen).toHaveBeenCalledTimes(2)
    stop()
  })

  it('reconecta con espera creciente tras un fallo', async () => {
    const fetchMock = vi.fn().mockRejectedValueOnce(new Error('red')).mockRejectedValueOnce(new Error('red')).mockReturnValue(new Promise(() => {}))
    vi.stubGlobal('fetch', fetchMock)
    const conexion: string[] = []
    const stop = followHaStream({ token: 't', onEvent: vi.fn(), onConnection: (c) => conexion.push(c), onUnauthorized: vi.fn(), onForbidden: vi.fn() })
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1999)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1)
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(conexion).toEqual(['connecting', 'connecting', 'offline'])
    stop()
  })

  it.each([
    [401, 1, 0],
    [403, 0, 1],
  ])('con %i para y avisa solo a quien toca', async (status, noAutorizado, prohibido) => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('', { status }))
    vi.stubGlobal('fetch', fetchMock)
    const onUnauthorized = vi.fn()
    const onForbidden = vi.fn()
    followHaStream({ token: 't', onEvent: vi.fn(), onConnection: vi.fn(), onUnauthorized, onForbidden })
    await flush()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(onUnauthorized).toHaveBeenCalledTimes(noAutorizado)
    expect(onForbidden).toHaveBeenCalledTimes(prohibido)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('la función devuelta lo para', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new Error('red'))
    vi.stubGlobal('fetch', fetchMock)
    const stop = followHaStream({ token: 't', onEvent: vi.fn(), onConnection: vi.fn(), onUnauthorized: vi.fn(), onForbidden: vi.fn() })
    await flush()
    stop()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
