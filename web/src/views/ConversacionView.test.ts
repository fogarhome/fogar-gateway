import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import type { GatewayEvent } from '@/lib/events'
import { useSessionStore } from '@/stores/session'
import { toasts } from '@/lib/toasts'
import ConversacionView from './ConversacionView.vue'

vi.mock('@/api/admin', () => ({
  listConversations: vi.fn().mockResolvedValue([]),
  getConversationLive: vi.fn(),
  getConversationMessages: vi.fn(),
  postMessage: vi.fn(),
  cancelTurn: vi.fn(),
  withdrawMessage: vi.fn(),
  getApprovals: vi.fn(),
  answerApproval: vi.fn(),
  archiveConversation: vi.fn(),
  deleteConversation: vi.fn(),
  getAttachment: vi.fn(),
}))
// Sin /events real: el test reparte los eventos a mano.
const oyentes = new Set<(event: GatewayEvent, id: number | null) => void>()
const emit = (event: GatewayEvent) => [...oyentes].forEach((l) => l(event, null))
vi.mock('@/stores/events', () => ({
  useEventsStore: () => ({
    connection: 'ready',
    ensure: vi.fn(),
    subscribe: (listener: (event: GatewayEvent, id: number | null) => void) => {
      oyentes.add(listener)
      return () => oyentes.delete(listener)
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
  document.body.replaceChildren(el) // in the document, as in the app (the scroll code queries it)
  createApp(RouterView).use(pinia).use(router).mount(el)
  useSessionStore(pinia).signIn('tok', 'dev1', { id: 'u1', username: 'ana', display_name: 'Ana', role: 'member' }, false)
  await flush()
  return el
}

beforeEach(() => {
  oyentes.clear()
  vi.clearAllMocks()
  admin.getConversationMessages.mockResolvedValue({ conversation_id: 'conv1', messages: [], has_more: false })
  admin.getConversationLive.mockResolvedValue({ as_of: 0, pending: [], turn: { turn_id: 't1', text: '' } } as never)
  admin.getApprovals.mockResolvedValue([])
})

describe('ConversacionView: following the end', () => {
  // jsdom has no layout: page height, viewport and element positions are faked.
  function layout(pageHeight: number, replyTop: number) {
    const scrolls: number[] = []
    vi.spyOn(window, 'scrollTo').mockImplementation(((o: ScrollToOptions) => scrolls.push(o.top ?? 0)) as never)
    Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, get: () => pageHeight })
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(
      () => ({ top: replyTop, bottom: replyTop + 10, left: 0, right: 0, width: 0, height: 10 }) as DOMRect,
    )
    return scrolls
  }
  const frame = () => new Promise((r) => requestAnimationFrame(() => r(null)))
  afterEach(() => vi.restoreAllMocks())

  it('a reply taller than the screen stops at its start, and following stops', async () => {
    await mount()
    const scrolls = layout(5000, 300) // reply starts at 300; page is far taller than the viewport
    emit({ type: 'token', conversation: 'conv1', turn_id: 't1', text: 'una respuesta larga' })
    await flush()
    await frame()
    expect(scrolls.at(-1)).toBe(300 - 96)
    emit({ type: 'token', conversation: 'conv1', turn_id: 't1', text: ' y más' })
    await flush()
    await frame()
    expect(scrolls).toHaveLength(1) // no longer dragged to the end
  })

  it('after stopping at a long reply, sending a message follows the end again', async () => {
    admin.postMessage.mockResolvedValue({ message_id: 'm1' } as never)
    const el = await mount()
    let scrolls = layout(5000, 300)
    emit({ type: 'token', conversation: 'conv1', turn_id: 't1', text: 'una respuesta larga' })
    await flush()
    await frame()
    emit({ type: 'turn_end', conversation: 'conv1', turn_id: 't1', reason: 'done' } as GatewayEvent)
    await flush()

    const caja = el.querySelector('textarea')!
    caja.value = 'otra pregunta'
    caja.dispatchEvent(new Event('input'))
    await flush()
    el.querySelector('form.redactar')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await flush()
    expect(admin.postMessage).toHaveBeenCalled()

    vi.restoreAllMocks()
    scrolls = layout(900, 600) // the new reply fits
    emit({ type: 'turn_start', conversation: 'conv1', turn_id: 't2', turn_seq: 2, origin: 'user', by: null } as GatewayEvent)
    emit({ type: 'token', conversation: 'conv1', turn_id: 't2', text: 'corta' })
    await flush()
    await frame()
    expect(scrolls.at(-1)).toBe(900)
  })

  it('a reply that fits keeps following the end', async () => {
    await mount()
    const scrolls = layout(900, 600) // reply from 600 to 900: shorter than the viewport
    emit({ type: 'token', conversation: 'conv1', turn_id: 't1', text: 'corta' })
    await flush()
    await frame()
    expect(scrolls.at(-1)).toBe(900)
  })
})

describe('ConversacionView: approvals (§20)', () => {
  const requested = {
    type: 'approval_requested', conversation: 'conv1', id: 'a1', kind: 'exec', title: 'Ejecutar un comando',
    summary: 'ls', risk: 'high', expires_at: new Date(Date.now() + 60_000).toISOString(),
  }

  it('a pending one docks above the message box, announced once; once answered it is one line under its turn', async () => {
    admin.answerApproval.mockResolvedValue({ id: 'a1', decision: 'approved' })
    const el = await mount()
    emit(requested)
    await flush()

    const card = el.querySelector('.pie .aprobaciones section')!
    expect(card.compareDocumentPosition(el.querySelector('form.redactar')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(card.closest('[aria-live]')).toBeNull()
    const anuncios = [...el.querySelectorAll('[aria-live]')].filter((r) => r.textContent?.includes('Fogar pide permiso'))
    expect(anuncios.map((r) => r.textContent)).toEqual(['Fogar pide permiso: Ejecutar un comando.'])

    ;[...card.querySelectorAll('button')].find((b) => b.textContent?.includes('Aprobar'))!.click()
    await flush()
    expect(admin.answerApproval).toHaveBeenCalledWith('a1', 'approve')

    emit({ type: 'approval_resolved', conversation: 'conv1', id: 'a1', decision: 'approved', by: 'Ana' })
    await flush()
    expect(el.querySelector('.pie .aprobaciones')).toBeNull()
    // Its turn is still open: a row of that turn's stack, not a receipt (tool-stack.md §5).
    expect(el.querySelector('.vivos .recibo')).toBeNull()
    const fila = el.querySelector('.vivos .pila li.permiso')!
    expect(fila.querySelector('.fr')?.textContent).toBe('Permiso para ejecutar un comando')
    expect(fila.querySelector('.sub')?.textContent).toBe('Aprobado por Ana')
  })

  it('resolved with no open turn, it stays one line under the turn that asked for it', async () => {
    const el = await mount()
    emit(requested)
    emit({ type: 'turn_end', conversation: 'conv1', turn_id: 't1', reason: 'done' })
    emit({ type: 'approval_resolved', conversation: 'conv1', id: 'a1', decision: 'approved', by: 'Ana' })
    await flush()
    expect(el.querySelector('.vivos .pila li.permiso')).toBeNull()
    const recibo = el.querySelector('.vivos .recibo')!
    expect(recibo.textContent).toContain('Ejecutar un comando')
    expect(recibo.textContent).toContain('Aprobado por Ana.')
    // Right under the turn that was open when it was asked for.
    expect(recibo.previousElementSibling?.textContent ?? '').not.toContain('Aprobado')
  })

  it('several pending ones stack: the one that expires first, and «y N más» unfolds the rest', async () => {
    const el = await mount()
    const later = new Date(Date.now() + 120_000).toISOString()
    emit({ ...requested, id: 'a2', title: 'Segunda', expires_at: later })
    emit(requested)
    await flush()
    const dock = el.querySelector('.pie .aprobaciones')!
    expect([...dock.querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['Ejecutar un comando'])
    const more = [...dock.querySelectorAll('button')].find((b) => b.textContent?.includes('y 1 más'))!
    expect(more.getAttribute('aria-expanded')).toBe('false')
    more.click()
    await flush()
    expect([...dock.querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['Ejecutar un comando', 'Segunda'])
  })

  it('the one-second clock runs only while something is pending', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      await mount()
      expect(vi.getTimerCount()).toBe(1) // only the view's 30 s clock
      emit(requested)
      await flush()
      expect(vi.getTimerCount()).toBe(2)
      emit({ type: 'approval_resolved', conversation: 'conv1', id: 'a1', decision: 'denied', by: null })
      await flush()
      expect(vi.getTimerCount()).toBe(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('the pending ones are read on entering', async () => {
    admin.getApprovals.mockResolvedValue([requested])
    const el = await mount()
    expect(admin.getApprovals).toHaveBeenCalledWith('conv1')
    expect(el.querySelector('.aprobaciones')?.textContent).toContain('Ejecutar un comando')
  })
})

describe('ConversacionView: regiones vivas (C7)', () => {
  // What the screen reader reads of a region: its text without the `aria-hidden` parts.
  const leido = (r: Element) => {
    const copia = r.cloneNode(true) as Element
    copia.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove())
    return copia.textContent ?? ''
  }

  it('no anida regiones activas, nada se anuncia durante el turno y su final una sola vez (tool-stack.md §4)', async () => {
    const el = await mount()
    emit({ type: 'turn_progress', conversation: 'conv1', turn_id: 't1', phase: 'tool', tool: 'ha_call_service' })
    emit({ type: 'turn_step', conversation: 'conv1', turn_id: 't1', step: 1, name: 'ha_call_service', state: 'running', ms: null })
    await flush()

    // The stack inside `.vivos` is marked `aria-live="off"`: only active regions count as nested.
    const activas = () => [...el.querySelectorAll('[aria-live]:not([aria-live="off"])')]
    expect(activas().length).toBeGreaterThan(1)
    for (const region of activas()) expect(region.parentElement!.closest('[aria-live]:not([aria-live="off"])')).toBeNull()
    expect(el.querySelector('.vivos .pila')?.getAttribute('aria-live')).toBe('off')
    const fuera = activas().filter((r) => !r.closest('.vivos'))
    expect(fuera.map(leido).join('')).not.toMatch(/Usando|Fogar ha/)

    emit({ type: 'turn_step', conversation: 'conv1', turn_id: 't1', step: 1, name: 'ha_call_service', state: 'failed', ms: 900 })
    emit({ type: 'turn_end', conversation: 'conv1', turn_id: 't1', reason: 'done' })
    await flush()
    expect(fuera.map(leido).join('')).not.toContain('Fogar ha') // ~60 ms after turn_end, not at once
    await new Promise((r) => setTimeout(r, 80))
    await flush()
    const anuncios = activas().filter((r) => /Fogar ha terminado/.test(leido(r)))
    expect(anuncios).toHaveLength(1)
    expect(anuncios[0]!.closest('.vivos')).toBeNull()
    expect(leido(anuncios[0]!)).toMatch(/^Fogar ha terminado: 1 paso en .+ segundos?, 1 de ellos ha fallado\.$/)
  })

  it('el historial no anuncia nada', async () => {
    admin.getConversationLive.mockResolvedValue({ as_of: 0, pending: [], turn: null } as never)
    admin.getConversationMessages.mockResolvedValue({
      conversation_id: 'conv1',
      has_more: false,
      messages: [{ role: 'assistant', text: 'Hecho', timestamp: null, steps: [{ name: 'exec', state: 'done' }] }],
    })
    const el = await mount()
    await new Promise((r) => setTimeout(r, 80))
    expect(el.querySelector('.pila .linea')?.textContent).toContain('Ejecutando un comando')
    const fuera = [...el.querySelectorAll('[aria-live]:not([aria-live="off"])')].filter((r) => !r.closest('.vivos'))
    expect(fuera.map(leido).join('')).toBe('')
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

describe('ConversacionView: archivos y eliminada desde otro sitio', () => {
  const elegir = async (el: Element, files: File[]) => {
    const input = el.querySelector<HTMLInputElement>('input[type=file]')!
    Object.defineProperty(input, 'files', { configurable: true, value: files })
    input.dispatchEvent(new Event('change'))
    for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 5)) // FileReader
    await flush()
  }
  const enviar = (el: Element) => el.querySelector<HTMLButtonElement>('form.redactar button[type=submit]')!

  it('un archivo sin texto se envía, y uno que no vale lo impide hasta quitarlo', async () => {
    admin.postMessage.mockResolvedValue({ message_id: 'm1' })
    const el = await mount()
    expect(enviar(el).disabled).toBe(true)
    await elegir(el, [new File(['hola'], 'nota.txt'), new File(['x'], 'cosa.zip')])
    expect(el.querySelector('.archivos')!.textContent).toContain('Este tipo no se admite')
    expect(enviar(el).disabled).toBe(true)
    el.querySelector<HTMLButtonElement>('[aria-label="Quitar cosa.zip"]')!.click()
    await flush()
    expect(enviar(el).disabled).toBe(false)
    el.querySelector('form.redactar')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await flush()
    expect(admin.postMessage).toHaveBeenCalledWith('conv1', '', false, [{ name: 'nota.txt', mime: 'text/plain', data: btoa('hola') }])
    expect(el.querySelector('.archivos')).toBeNull()
  })

  it('si el envío falla, los archivos siguen ahí', async () => {
    admin.postMessage.mockRejectedValue(new Error('x'))
    const el = await mount()
    await elegir(el, [new File(['hola'], 'nota.txt')])
    el.querySelector('form.redactar')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await flush()
    expect(el.querySelector('.archivos')!.textContent).toContain('nota.txt')
  })

  it('al releer lo dicho, cada foto sigue con su mensaje', async () => {
    const foto = (id: string) => ({ id, role: 'user' as const, text: id, timestamp: null, attachments: [{ index: 0, name: `${id}.jpg`, mime: 'image/jpeg', size: 1 }] })
    admin.getAttachment.mockImplementation(async (_c, m) => new Blob([m]))
    admin.getConversationMessages.mockResolvedValueOnce({ conversation_id: 'conv1', messages: [foto('nueva')], has_more: true })
    const el = await mount()
    await new Promise((r) => setTimeout(r, 20))
    admin.getConversationMessages.mockResolvedValueOnce({ conversation_id: 'conv1', messages: [foto('vieja'), foto('nueva')], has_more: false })
    ;[...el.querySelectorAll('button')].find((b) => /mil/.test(b.textContent!))!.click()
    await flush()
    await new Promise((r) => setTimeout(r, 20))
    expect([...el.querySelectorAll('.foto img')].map((i) => [i.getAttribute('alt'), atob(i.getAttribute('src')!.split(',')[1]!)])).toEqual([
      ['vieja.jpg', 'vieja'],
      ['nueva.jpg', 'nueva'],
    ])
  })

  it('si te vas y el envío falla, te enteras', async () => {
    let fallar: (e: Error) => void = () => {}
    admin.postMessage.mockReturnValue(new Promise((_, no) => (fallar = no)))
    const el = await mount()
    await elegir(el, [new File(['hola'], 'nota.txt')])
    el.querySelector('form.redactar')!.dispatchEvent(new Event('submit', { cancelable: true }))
    emit({ type: 'conversation_deleted', conversation: 'conv1' }) // se sale de la vista
    await flush()
    await new Promise((r) => setTimeout(r, 0))
    fallar(new Error('x'))
    await flush()
    expect(toasts[0]!.title).toMatch(/^Tu mensaje en .* no se ha enviado$/)
  })

  it('si la eliminan desde otro aparato, se sale a la lista', async () => {
    const el = await mount()
    expect(el.querySelector('form.redactar')).not.toBeNull()
    emit({ type: 'conversation_deleted', conversation: 'otra' })
    await flush()
    expect(el.querySelector('form.redactar')).not.toBeNull()
    emit({ type: 'conversation_deleted', conversation: 'conv1' })
    await flush()
    await new Promise((r) => setTimeout(r, 0))
    expect(el.querySelector('form.redactar')).toBeNull()
  })
})
