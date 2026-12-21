import { describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createApp, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useApprovalsStore } from '@/stores/approvals'
import { useEventsStore } from '@/stores/events'
import BandejaAprobaciones from './BandejaAprobaciones.vue'

vi.mock('@/api/admin', () => ({ getAllApprovals: vi.fn(() => Promise.resolve([])), answerApproval: vi.fn() }))

// The inbox (§20): a counter only with something pending, a panel with every conversation's cards.

const requested = (id: string, conversation: string, risk = 'normal') => ({
  type: 'approval_requested', id, conversation, kind: 'plugin', title: `Pide <b>${id}</b>`, summary: '', risk,
  expires_at: new Date(Date.now() + 60_000).toISOString(),
})

async function mount() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const ensure = vi.spyOn(useEventsStore(), 'ensure').mockImplementation(() => {})
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: { render: () => null } }] })
  await router.push('/conversaciones')
  const el = document.createElement('div')
  document.body.append(el)
  createApp({ render: () => h(BandejaAprobaciones, { donde: 'escritorio' }) }).use(pinia).use(router).mount(el)
  await nextTick()
  return { el, store: useApprovalsStore(), ensure }
}

describe('BandejaAprobaciones', () => {
  it('shows nothing until something waits, then a counter that opens every card as text', async () => {
    const { el, store } = await mount()
    expect(el.querySelector('button')).toBeNull()
    store.board.apply(requested('a', 'c1', 'high'))
    store.board.apply(requested('b', 'c2'))
    await nextTick()
    const counter = el.querySelector('button')!
    expect(counter.textContent).toContain('2 permisos pendientes')
    expect(counter.getAttribute('aria-expanded')).toBe('false')
    counter.click()
    await nextTick()
    await nextTick()
    const panel = el.querySelector('#bandeja-escritorio')!
    expect(counter.getAttribute('aria-expanded')).toBe('true')
    expect(panel.querySelectorAll('section.aprobacion')).toHaveLength(2)
    expect(panel.querySelector('b')).toBeNull() // OpenClaw's text, never HTML
    expect(panel.textContent).toContain('la aprueba un administrador')
    expect(panel.querySelector('[aria-labelledby="bandeja-escritorio-a"]')).not.toBeNull()
    expect([...panel.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual(['/conversaciones/c1', '/conversaciones/c2'])
    panel.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await nextTick()
    expect(el.querySelector('#bandeja-escritorio')).toBeNull()
    expect(document.activeElement).toBe(counter)
    store.board.apply({ type: 'approval_resolved', id: 'a', conversation: 'c1', decision: 'approved', by: 'Ana' })
    store.board.apply({ type: 'approval_resolved', id: 'b', conversation: 'c2', decision: 'expired', by: null })
    await nextTick()
    expect(el.querySelector('button')).toBeNull()
  })

  it('opening the panel reopens /events, which a 401/403 had stopped', async () => {
    const { el, store, ensure } = await mount()
    store.board.apply(requested('a', 'c1'))
    await nextTick()
    ensure.mockClear()
    el.querySelector('button')!.click()
    await nextTick()
    expect(ensure).toHaveBeenCalledTimes(1)
    el.remove() // its open panel's id would shadow the next test's (querySelector resolves #id document-wide)
  })

  it('announces a normal request politely and only a high-risk one assertively', async () => {
    const { el, store } = await mount()
    const regions = () => ({
      assertive: el.querySelector('[aria-live="assertive"]')!.textContent,
      polite: el.querySelector('[aria-live="polite"]')!.textContent,
    })
    store.board.apply(requested('a', 'c1'))
    await nextTick()
    expect(regions()).toEqual({ assertive: '', polite: 'Fogar pide permiso: Pide <b>a</b>.' })
    store.board.apply(requested('b', 'c2', 'high'))
    await nextTick()
    expect(regions()).toEqual({ assertive: 'Fogar pide permiso: Pide <b>b</b>.', polite: '' })
  })

  it('a list with a high-risk request is assertive even when it is not the last one', async () => {
    const { el, store } = await mount()
    store.board.load([requested('h', 'c1', 'high'), requested('n', 'c2')])
    await nextTick()
    expect(el.querySelector('[aria-live="assertive"]')!.textContent).toBe('Fogar pide permiso para 2 cosas.')
    expect(el.querySelector('[aria-live="polite"]')!.textContent).toBe('')
  })

  it('answering the last one keeps focus in the panel, which says nothing is left', async () => {
    const { el, store } = await mount()
    store.board.apply(requested('a', 'c1'))
    await nextTick()
    el.querySelector('button')!.click()
    await nextTick()
    await nextTick()
    ;(el.querySelector('#bandeja-escritorio button') as HTMLButtonElement).focus()
    store.board.apply({ type: 'approval_resolved', id: 'a', conversation: 'c1', decision: 'approved', by: 'Ana' })
    store.board.items = store.board.items.filter((x) => !x.outcome)
    await nextTick()
    await nextTick()
    const panel = el.querySelector('#bandeja-escritorio')!
    expect(panel.textContent).toContain('No queda nada pendiente.')
    expect(document.activeElement).toBe(panel)
  })
})
