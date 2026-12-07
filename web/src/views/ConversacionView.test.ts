import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import type { GatewayEvent } from '@/lib/events'
import { useSessionStore } from '@/stores/session'
import ConversacionView from './ConversacionView.vue'

vi.mock('@/api/admin', () => ({
  listConversations: vi.fn().mockResolvedValue([]),
  getConversationLive: vi.fn(),
  getConversationMessages: vi.fn(),
  postMessage: vi.fn(),
  cancelTurn: vi.fn(),
  withdrawMessage: vi.fn(),
  postUiAction: vi.fn(),
}))
// Sin /events real: el test reparte los eventos a mano.
let emit: (event: GatewayEvent) => void = () => {}
vi.mock('@/stores/events', () => ({
  useEventsStore: () => ({
    connection: 'ready',
    ensure: vi.fn(),
    subscribe: (listener: (event: GatewayEvent, id: number | null) => void) => {
      emit = (event) => listener(event, null)
      return () => {}
    },
  }),
}))
const admin = vi.mocked(await import('@/api/admin'))

const flush = async () => {
  for (let i = 0; i < 8; i++) await nextTick()
}

async function mount() {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/c/:id', component: ConversacionView }, { path: '/conversaciones', component: { render: () => null } }] })
  await router.push('/c/conv1')
  const pinia = createPinia()
  const el = document.createElement('div')
  createApp(RouterView).use(pinia).use(router).mount(el)
  useSessionStore(pinia).signIn('tok', 'dev1', { id: 'u1', username: 'ana', display_name: 'Ana', role: 'member' }, false)
  await flush()
  return el
}

beforeEach(() => {
  vi.clearAllMocks()
  admin.getConversationMessages.mockResolvedValue({ conversation_id: 'conv1', messages: [], has_more: false })
  admin.getConversationLive.mockResolvedValue({ as_of: 0, pending: [], turn: { turn_id: 't1', text: '' } } as never)
})

describe('ConversacionView: regiones vivas (C7)', () => {
  it('no anida regiones aria-live y anuncia el progreso una sola vez', async () => {
    const el = await mount()
    emit({ type: 'turn_progress', conversation: 'conv1', turn_id: 't1', phase: 'tool', tool: 'ha_call_service' })
    await flush()

    const vivas = [...el.querySelectorAll('[aria-live]')]
    expect(vivas.length).toBeGreaterThan(1)
    for (const region of vivas) expect(region.parentElement!.closest('[aria-live]')).toBeNull()

    // Lo que lee el lector: el texto sin lo `aria-hidden` (la línea visual del progreso).
    const leido = (r: Element) => {
      const copia = r.cloneNode(true) as Element
      copia.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove())
      return copia.textContent ?? ''
    }
    const anuncios = vivas.filter((r) => leido(r).includes('Usando ha_call_service…'))
    expect(anuncios).toHaveLength(1)
    expect(anuncios[0]!.closest('.vivos')).toBeNull()
  })

  it('la respuesta en streaming sigue dentro de una región viva que anuncia el texto', async () => {
    const el = await mount()
    emit({ type: 'token', conversation: 'conv1', turn_id: 't1', text: 'Hola' })
    await flush()

    const vivos = el.querySelector('.vivos')!
    expect(vivos.getAttribute('aria-live')).toBe('polite')
    expect(vivos.getAttribute('aria-relevant')).toContain('text')
    expect(vivos.textContent).toContain('Hola')
  })
})

describe('ConversacionView: superficies (fogar.ui, C2)', () => {
  const SURFACE = {
    v: 1,
    surfaceId: 's1',
    text: '¿Pago?',
    answers: {},
    blocks: [{ type: 'approval', id: 'b1', title: '¿Pago la señal?' }],
  }

  it('pinta las vigentes y un botón contesta por el gateway', async () => {
    admin.getConversationLive.mockResolvedValue({ as_of: 0, pending: [], turn: null, surfaces: [SURFACE] } as never)
    admin.postUiAction.mockResolvedValue({ message_id: 'm1' })
    const el = await mount()
    expect(el.textContent).toContain('¿Pago la señal?')
    ;[...el.querySelectorAll('button')].find((b) => b.textContent === 'Aprobar')!.click()
    await flush()
    expect(admin.postUiAction).toHaveBeenCalledWith('conv1', 's1', 'b1', { decision: 'approve' })
  })

  it('la que llega por /events ya contestada sale marcada', async () => {
    admin.getConversationLive.mockResolvedValue({ as_of: 0, pending: [], turn: null } as never)
    const el = await mount()
    emit({ type: 'ui_surface', conversation: 'conv1', surface: { ...SURFACE, answers: { b1: ['reject'] } } })
    await flush()
    expect(el.textContent).toContain('Rechazado')
    expect([...el.querySelectorAll('button')].some((b) => b.textContent === 'Aprobar')).toBe(false)
  })
})
