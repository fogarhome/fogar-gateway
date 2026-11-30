import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { GatewayState } from '@/api/types'
import { useLiveStore } from '@/stores/live'
import EstadoView from './EstadoView.vue'

vi.mock('@/api/admin', () => ({
  getOrchestratorStatus: vi.fn(() => Promise.reject(new Error('sin detalle'))),
  getTranscriberStatus: vi.fn(() => Promise.reject(new Error('sin detalle'))),
  getTtsStatus: vi.fn(() => Promise.reject(new Error('sin detalle'))),
  getReady: vi.fn(),
  reconnectOrchestrator: vi.fn(),
}))

const base = {
  gateway: { started_at: '2026-11-30T10:00:00', uptime_s: 100, version: '5.0.0' },
  services: {
    orchestrator: { state: 'CONNECTED', last_error: null },
    stt: { provider: 'fogar', state: 'CONNECTED', last_error: null },
    tts: { provider: 'fogar', state: 'CONNECTED', last_error: null },
  },
  totals: {
    sessions_opened: 0,
    sessions_closed: {},
    handshake_rejected: {},
    turns: { normal: 0, push: 0 },
    turn_errors: {},
    sessions_active: 0,
  },
  sessions: [],
} as unknown as GatewayState

async function mount(state: GatewayState) {
  const pinia = createPinia()
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: EstadoView }] })
  await router.push('/')
  const el = document.createElement('div')
  createApp(EstadoView).use(pinia).use(router).mount(el)
  useLiveStore().state = state
  for (let i = 0; i < 5; i++) await nextTick()
  return el.querySelector('[data-testid="puente-ha"]')?.textContent?.trim()
}

beforeEach(() => {
  vi.clearAllMocks()
  // jsdom no trae ResizeObserver y el lienzo de servicios lo usa.
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
})

describe('EstadoView: puente de Home Assistant', () => {
  it('conectado: desde cuándo y la versión de HA', async () => {
    const texto = await mount({
      ...base,
      home_assistant: {
        connected: true,
        device: { id: 'd1', name: 'HA' },
        since: '2026-11-30T10:00:00',
        ha_version: '2026.11.2',
        integration_version: '0.3.0',
      },
    })
    expect(texto).toContain('Home Assistant: conectado desde')
    expect(texto).toContain('(HA 2026.11.2)')
  })

  it('sin conectar', async () => {
    expect(await mount({ ...base, home_assistant: { connected: false } })).toBe('Home Assistant: sin conectar')
  })

  it('un gateway anterior, sin el bloque, también', async () => {
    expect(await mount(base)).toBe('Home Assistant: sin conectar')
  })
})
