import type { HaStreamEvent } from './types'
import { createSseParser, type StreamConnection } from './stateStream'

export interface HaStreamOptions {
  token: string
  onEvent: (event: HaStreamEvent) => void
  onConnection: (connection: StreamConnection) => void
  /** 401: la credencial ya no vale. */
  onUnauthorized: () => void
  /** 403: la credencial vale, pero sin `home:read`. El flujo queda parado para siempre. */
  onForbidden: () => void
}

const MAX_BACKOFF_MS = 30_000

/**
 * Sigue /home/ha/stream (la casa de Home Assistant, #462) con la misma reconexión que
 * /system/state/stream: fetch con Bearer, el gateway corta cada flujo a los ~25 s y se reabre al
 * momento; si falla, espera creciente (1 s → 30 s); con la pestaña oculta se para.
 * 401 y 403 paran para siempre (401: onUnauthorized; 403: onForbidden, sin cerrar sesión). Devuelve la función que lo detiene.
 */
export function followHaStream(options: HaStreamOptions): () => void {
  let stopped = false
  let controller: AbortController | null = null
  let retryTimer: ReturnType<typeof setTimeout> | null = null
  let failures = 0

  async function connect(): Promise<void> {
    if (stopped || document.hidden) return
    const ctrl = new AbortController()
    controller = ctrl
    const decoder = new TextDecoder()
    try {
      const response = await fetch('/home/ha/stream', {
        headers: { Authorization: `Bearer ${options.token}`, Accept: 'text/event-stream' },
        signal: ctrl.signal,
      })
      if (response.status === 401 || response.status === 403) {
        stopped = true
        if (response.status === 401) options.onUnauthorized()
        else options.onForbidden()
        return
      }
      if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)

      const parse = createSseParser((data) => {
        failures = 0
        options.onConnection('live')
        options.onEvent(JSON.parse(data) as HaStreamEvent)
      })
      const reader = response.body.getReader()
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        parse(decoder.decode(value, { stream: true }))
      }
      void connect()
    } catch {
      if (stopped || ctrl.signal.aborted) return
      failures += 1
      options.onConnection(failures > 1 ? 'offline' : 'connecting')
      const delay = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** (failures - 1))
      retryTimer = setTimeout(() => void connect(), delay)
    }
  }

  function onVisibility(): void {
    if (document.hidden) {
      controller?.abort()
      if (retryTimer) clearTimeout(retryTimer)
    } else {
      failures = 0
      void connect()
    }
  }

  document.addEventListener('visibilitychange', onVisibility)
  options.onConnection('connecting')
  void connect()

  return () => {
    stopped = true
    controller?.abort()
    if (retryTimer) clearTimeout(retryTimer)
    document.removeEventListener('visibilitychange', onVisibility)
  }
}
