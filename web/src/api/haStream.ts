import type { HaStreamEvent } from './types'
import type { StreamConnection } from './stateStream'
import { SseParser } from '@/lib/events'

export interface HaStreamOptions {
  token: string
  onEvent: (event: HaStreamEvent) => void
  /** Cada conexión que el gateway acepta (200), antes de sus eventos. */
  onOpen?: () => void
  onConnection: (connection: StreamConnection) => void
  /** 401: la credencial ya no vale. */
  onUnauthorized: () => void
  /** 403: la credencial vale, pero sin `home:read`. El flujo queda parado para siempre. */
  onForbidden: () => void
}

const MAX_BACKOFF_MS = 30_000

/**
 * Sigue /home/ha/stream (la casa de Home Assistant, #462) con la misma reconexión que
 * /system/state/stream: fetch con Bearer, el gateway corta cada flujo a los ~10 min y se reabre al
 * momento; si falla, espera creciente (1 s → 30 s); con la pestaña oculta se para. Al reabrir manda
 * el `Last-Event-ID` del último evento: si el gateway aún lo tiene, solo llega lo perdido, no la casa.
 * 401 y 403 paran para siempre (401: onUnauthorized; 403: onForbidden, sin cerrar sesión). Devuelve la función que lo detiene.
 */
export function followHaStream(options: HaStreamOptions): () => void {
  let stopped = false
  let controller: AbortController | null = null
  let retryTimer: ReturnType<typeof setTimeout> | null = null
  let failures = 0
  let lastId: number | null = null

  async function connect(): Promise<void> {
    if (stopped || document.hidden) return
    const ctrl = new AbortController()
    controller = ctrl
    const decoder = new TextDecoder()
    try {
      const headers: Record<string, string> = { Authorization: `Bearer ${options.token}`, Accept: 'text/event-stream' }
      if (lastId != null) headers['Last-Event-ID'] = String(lastId)
      const response = await fetch('/home/ha/stream', { headers, signal: ctrl.signal })
      if (response.status === 401 || response.status === 403) {
        stopped = true
        if (response.status === 401) options.onUnauthorized()
        else options.onForbidden()
        return
      }
      if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)

      options.onOpen?.()
      const parser = new SseParser()
      const reader = response.body.getReader()
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        for (const { id, data } of parser.push(decoder.decode(value, { stream: true }))) {
          failures = 0
          options.onConnection('live')
          options.onEvent(JSON.parse(data) as HaStreamEvent)
          if (id != null) lastId = id // después de aplicarlo: un evento que falla se vuelve a pedir
        }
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
