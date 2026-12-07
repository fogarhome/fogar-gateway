import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { GatewayState, ToolsState } from '@/api/types'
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

describe('EstadoView: plugin Fogar (#480)', () => {
  const plugin = async (tools?: ToolsState) => {
    const el = document.createElement('div')
    const pinia = createPinia()
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: EstadoView }] })
    await router.push('/')
    createApp(EstadoView).use(pinia).use(router).mount(el)
    useLiveStore().state = { ...base, ...(tools ? { tools } : {}) }
    for (let i = 0; i < 5; i++) await nextTick()
    return el.querySelector('[data-testid="plugin-fogar"]')?.textContent?.replace(/\s+/g, ' ').trim()
  }
  const bloque = (p: Partial<ToolsState>): ToolsState => ({ status: 'ok', version: '0.1.0', families: { tv: ['tv_activity'] }, unknown_tools: [], devices: 1, ...p })

  it('missing: «Plugin Fogar no instalado»', async () => {
    expect(await plugin(bloque({ status: 'missing', version: null, families: {} }))).toBe('Plugin Fogar no instalado')
  })

  it('ok: versión, familias y aparatos', async () => {
    expect(await plugin(bloque({}))).toBe('Plugin Fogar v0.1.0 · familias: tv · 1 aparato')
  })

  it('nombres que el plugin no conoce, en un aviso aparte', async () => {
    const texto = await plugin(bloque({ unknown_tools: ['tv_nueva', 'tv_otra'] }))
    expect(texto).toContain('tv_nueva, tv_otra')
    expect(texto).toContain('actualiza el plugin')
  })

  it('un gateway anterior, sin el bloque, no pinta nada', async () => {
    expect(await plugin()).toBeUndefined()
  })
})

describe('EstadoView: aviso de versión nueva del plugin (5.5)', () => {
  const aviso = async (tools: Partial<ToolsState>) => {
    const el = document.createElement('div')
    const pinia = createPinia()
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: EstadoView }, { path: '/ajustes/orquestador', component: EstadoView }] })
    await router.push('/')
    createApp(EstadoView).use(pinia).use(router).mount(el)
    useLiveStore().state = { ...base, tools: { status: 'ok', version: '0.2.0', families: {}, unknown_tools: [], devices: 0, ...tools } }
    for (let i = 0; i < 5; i++) await nextTick()
    return el.querySelector('[data-testid="plugin-nuevo"]')
  }

  it('aparece si latest es más nueva, con el enlace a Ajustes → Orquestador', async () => {
    const p = await aviso({ latest: '0.10.0', version: '0.9.0' })
    expect(p?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Hay una versión nueva del plugin Fogar (0.10.0). Ver en Ajustes')
    expect(p?.querySelector('a')?.getAttribute('href')).toBe('/ajustes/orquestador')
  })

  it.each([
    ['la misma', { latest: '0.2.0' }],
    ['una más vieja', { latest: '0.1.9' }],
    ['sin latest', { latest: null }],
    ['sin versión instalada', { latest: '0.3.0', version: null, status: 'missing' as const }],
    ['un gateway anterior', {}],
  ])('no aparece con %s', async (_, tools) => {
    expect(await aviso(tools)).toBeNull()
  })
})
