import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import { applyStep, approvalRow, historyRows, type StackMode, type StackRow } from '@/lib/toolStack'
import ToolStack from './ToolStack.vue'

// Mounted by hand (no @vue/test-utils), in the document so focus can be checked.
interface Props {
  rows: StackRow[]
  modo: StackMode
  startedAt?: number | null
  endedAt?: number | null
}
const apps: ReturnType<typeof createApp>[] = []
afterEach(() => {
  apps.splice(0).forEach((a) => a.unmount())
  document.body.replaceChildren()
})
function mount(props: Props) {
  const state = reactive(props) as Props
  const el = document.createElement('div')
  document.body.append(el)
  const app = createApp({ render: () => h(ToolStack, state) })
  apps.push(app)
  app.mount(el)
  return { el, state }
}
const linea = (el: Element) => el.querySelector<HTMLButtonElement>('button.linea')!
const masBtn = (el: Element) => el.querySelector<HTMLButtonElement>('.mas')
const visible = (el: Element) => [...el.querySelector('.linea .resumen')!.children].map((s) => s.textContent).join(' ')
/** What the cut shows: rows (key, classes, phrase, second line) and the button. Times aside. */
function cut(el: Element) {
  return {
    rows: [...el.querySelectorAll('li')].map((li) => [
      li.dataset.key,
      [...li.classList].filter((c) => !['llega', 'cambia'].includes(c) && !c.startsWith('data-')).sort().join(' '),
      li.querySelector('.fr')?.textContent,
      li.querySelector('.sub')?.textContent ?? null,
    ]),
    more: masBtn(el)?.textContent?.trim() ?? null,
    moreSaid: masBtn(el)?.getAttribute('aria-label') ?? null,
  }
}

describe('ToolStack: the line', () => {
  it('a native button that toggles aria-expanded and controls the list', async () => {
    const { el } = mount({ rows: historyRows([{ name: 'exec', state: 'done' }]), modo: 'history' })
    const btn = linea(el)
    expect(btn.getAttribute('type')).toBe('button')
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    const list = document.getElementById(btn.getAttribute('aria-controls')!)!
    expect(list.querySelector('ol')?.getAttribute('aria-label')).toBe('Pasos')
    btn.click()
    await nextTick()
    expect(btn.getAttribute('aria-expanded')).toBe('true')
    expect(el.querySelector('.pila')?.classList).toContain('abierta')
    btn.click()
    await nextTick()
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement === btn || document.activeElement === document.body).toBe(true)
  })

  it('live with no rows yet: «Pensando», disabled (aria-disabled), a click does nothing', async () => {
    const { el } = mount({ rows: [], modo: 'live', startedAt: Date.now() })
    const btn = linea(el)
    expect(btn.getAttribute('aria-disabled')).toBe('true')
    expect(btn.textContent).toContain('Pensando')
    btn.click()
    await nextTick()
    expect(btn.getAttribute('aria-expanded')).toBe('false')
  })

  it('its accessible text is one hidden sentence; the visible pieces are aria-hidden', () => {
    const rows = historyRows([{ name: 'memory_get', state: 'done' }, { name: 'tv_open', state: 'failed' }, { name: 'ha_x', state: 'done' }])
    const { el } = mount({ rows, modo: 'history' })
    expect(visible(el)).toBe('3 pasos · 1 fallido · memoria, tele y casa')
    expect(linea(el).querySelector('.fg-solo-lector')?.textContent).toBe('Pasos de esta respuesta: 3 pasos, 1 fallido, memoria, tele y casa')
    expect(linea(el).querySelector('.fallo')).not.toBeNull() // the triangle, not the ✓
  })
})

describe('ToolStack: rows', () => {
  it('a repeated step updates its row without re-creating the list or the row', async () => {
    const rows: StackRow[] = reactive([])
    const t0 = Date.now()
    applyStep(rows, { step: 1, name: 'web_search', state: 'running', ms: null }, t0)
    const { el } = mount({ rows, modo: 'live', startedAt: t0 })
    const ol = el.querySelector('ol')!
    const li = el.querySelector('li')!
    expect(li.querySelector('.est')?.textContent).toBe('En curso')
    applyStep(rows, { step: 1, name: 'web_search', state: 'done', ms: 1840 }, t0)
    await nextTick()
    expect(el.querySelector('ol')).toBe(ol)
    expect(el.querySelector('li')).toBe(li)
    expect(li.querySelector('.est')).toBeNull()
    expect(li.querySelector('.dur')?.textContent).toBe('1,8 s')
    expect(li.querySelector('.fg-solo-lector')?.textContent).toBe('Buscando en la web: hecho, 1,8 segundos')
  })

  it('a step still running at turn_end: no mark, «Sin terminar» in words, no duration', async () => {
    const rows: StackRow[] = reactive([])
    const t0 = Date.now() - 3000
    applyStep(rows, { step: 1, name: 'web_fetch', state: 'running', ms: null }, t0)
    const { el, state } = mount({ rows, modo: 'live', startedAt: t0 })
    expect(el.querySelector('li svg')).toBeNull()
    expect(el.querySelector('li .est')?.textContent).toBe('En curso')
    state.modo = 'done'
    state.endedAt = Date.now()
    await nextTick()
    const li = el.querySelector('li')!
    expect(li.querySelector('svg')).toBeNull()
    expect(li.querySelector('.est')?.textContent).toBe('Sin terminar')
    expect(li.querySelector('.dur')).toBeNull()
    expect(li.querySelector('.fg-solo-lector')?.textContent).toBe('Leyendo una página: sin terminar')
    expect(visible(el)).toBe('Leyendo una página · 3 s')
  })

  it('history: no times anywhere, no duration column', () => {
    const { el } = mount({ rows: historyRows([{ name: 'web_search', state: 'done' }, { name: 'tv_x', state: 'failed' }]), modo: 'history' })
    expect(el.querySelector('.dur, .time')).toBeNull()
    expect(el.querySelector('li .est')?.textContent).toBe('Falló')
    expect(visible(el)).toBe('2 pasos · 1 fallido · web y tele')
  })

  it('a server tool: «Usando <servidor>», its own name and what it did on a dim second line', () => {
    const { el } = mount({
      rows: historyRows([{ name: 'mcp__github__list_pull_requests', state: 'done', detail: 'fogar-gateway' }, { name: 'exec', state: 'done' }]),
      modo: 'history',
    })
    const [known, plain] = el.querySelectorAll('li')
    expect(known!.querySelector('.fr')?.textContent).toBe('Usando Github')
    const sub = known!.querySelector('.sub')!
    expect(sub.textContent).toBe('list_pull_requests · fogar-gateway')
    expect(sub.getAttribute('title')).toBe('list_pull_requests · fogar-gateway')
    expect(sub.getAttribute('dir')).toBe('auto')
    expect(plain!.querySelector('.sub')).toBeNull()
  })

  it('a step with its input and output opens in place: Entrada and Salida, as text', async () => {
    const { el } = mount({
      rows: historyRows([
        { name: 'exec', state: 'done', detail: 'ls', input: 'ls', output: '<b>a</b>\nb' },
        { name: 'exec', state: 'failed', input: 'rm x', output: 'no such file' },
        { name: 'exec', state: 'done' },
      ]),
      modo: 'history',
    })
    const [ok, bad, bare] = [...el.querySelectorAll('li')]
    const btn = ok!.querySelector<HTMLButtonElement>('button.paso-c')!
    expect(btn.getAttribute('type')).toBe('button')
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(btn.textContent).toContain('Ejecutando un comando: hecho')
    const panel = document.getElementById(btn.getAttribute('aria-controls')!)!
    expect(panel.classList).not.toContain('abierto')
    btn.click()
    await nextTick()
    expect(btn.getAttribute('aria-expanded')).toBe('true')
    expect(panel.classList).toContain('abierto')
    const blocks = [...panel.querySelectorAll('.io-b')].map((b) => [b.querySelector('.io-t')!.textContent, b.querySelector('pre')!.textContent])
    expect(blocks).toEqual([['Entrada', 'ls'], ['Salida', '<b>a</b>\nb']])
    expect(panel.querySelector('b')).toBeNull()
    const pre = panel.querySelector('pre')!
    expect(pre.getAttribute('tabindex')).toBe('0')
    expect(document.getElementById(pre.getAttribute('aria-labelledby')!)?.textContent).toBe('Entrada')
    btn.click()
    await nextTick()
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(bad!.querySelector('.io-pre.error')?.textContent).toBe('no such file')
    expect(bad!.querySelectorAll('.io-t')[1]?.textContent).toBe('Error')
    expect(bare!.querySelector('button, .io')).toBeNull()
  })

  it('an approval: two lines, the result in text (never HTML)', () => {
    const rows = [approvalRow({ id: 'x', title: 'Ejecutar <b>rm</b>', outcome: 'approved', by: 'Sito' })]
    const { el } = mount({ rows, modo: 'done', startedAt: 0, endedAt: 1000 })
    const li = el.querySelector('li.permiso')!
    expect(li.querySelector('.fr')?.textContent).toBe('Permiso para ejecutar <b>rm</b>')
    expect(li.querySelector('b')).toBeNull()
    expect(li.querySelector('.sub')?.textContent).toBe('Aprobado por Sito')
    expect(li.querySelector('.dur')).toBeNull()
  })
})

describe('ToolStack: the cut', () => {
  it('live converges with finished and reopened: 30 rows, failures then approvals first, «Ver 20 pasos más»', async () => {
    const t0 = Date.now()
    const rows: StackRow[] = reactive([])
    const live = mount({ rows, modo: 'live', startedAt: t0 })
    const done = mount({ rows, modo: 'done', startedAt: t0, endedAt: t0 + 60_000 })
    const names = ['exec', 'read', 'web_fetch']
    for (let i = 1; i <= 28; i++) {
      applyStep(rows, { step: i, name: names[i % 3], state: 'running', ms: null }, t0)
      if (i === 15) rows.push(approvalRow({ id: 'p1', title: 'Ejecutar un comando', outcome: 'denied', by: 'Ana' }))
      if (i === 25) rows.push(approvalRow({ id: 'p2', title: 'Leer el correo', outcome: 'approved', by: null }))
      if (i > 2) applyStep(rows, { step: i - 2, name: names[(i - 2) % 3], state: [12, 20].includes(i - 2) ? 'failed' : 'done', ms: 800 }, t0)
      await nextTick()
      expect(cut(live.el)).toEqual(cut(done.el)) // at every instant, the same cut
    }
    applyStep(rows, { step: 27, name: names[0], state: 'done', ms: 500 }, t0)
    applyStep(rows, { step: 28, name: names[1], state: 'done', ms: 500 }, t0)
    live.state.modo = 'done'
    live.state.endedAt = t0 + 60_000
    await nextTick()
    const final = cut(live.el)
    expect(final).toEqual(cut(done.el))
    expect(rows).toHaveLength(30)
    expect(final.rows).toHaveLength(10)
    expect(final.rows.map((r) => r[0])).toEqual(['s1', 's2', 's3', 's4', 's5', 's6', 's12', 'a-p1', 's20', 'a-p2'])
    expect(final.more).toBe('Ver 20 pasos más')
    expect(final.moreSaid).toBe('Ver 20 pasos más, todos hechos')

    // Reopened from history (steps only, no approvals there): the same cut as finished.
    const steps = rows.filter((r) => r.kind === 'step')
    const reopened = mount({ rows: historyRows(steps.map((r) => ({ name: r.name, state: r.state }))), modo: 'history' })
    const finished = mount({ rows: steps, modo: 'done', startedAt: t0, endedAt: t0 + 60_000 })
    expect(cut(reopened.el)).toEqual(cut(finished.el))
    expect(cut(reopened.el).more).toBe('Ver 18 pasos más')
  })

  it('«Ver N pasos más» moves focus to the first revealed row; «Ver menos» keeps it on the button', async () => {
    const rows = historyRows(Array.from({ length: 12 }, () => ({ name: 'exec', state: 'done' })))
    const { el } = mount({ rows, modo: 'history' })
    linea(el).click()
    await nextTick()
    expect(el.querySelectorAll('li')).toHaveLength(10)
    const mas = masBtn(el)!
    expect(mas.textContent?.trim()).toBe('Ver 2 pasos más')
    mas.focus()
    mas.click()
    await nextTick()
    await nextTick()
    expect(el.querySelectorAll('li')).toHaveLength(12)
    expect(document.activeElement).toBe(el.querySelector('li[data-key="s11"]'))
    expect(document.activeElement?.getAttribute('tabindex')).toBe('-1')
    expect(masBtn(el)!.textContent?.trim()).toBe('Ver menos')
    expect(masBtn(el)!.hasAttribute('aria-label')).toBe(false)
    masBtn(el)!.focus()
    masBtn(el)!.click()
    await nextTick()
    expect(el.querySelectorAll('li')).toHaveLength(10)
    expect(document.activeElement).toBe(masBtn(el))
  })

  it('no button up to 10 rows', () => {
    const { el } = mount({ rows: historyRows(Array.from({ length: 10 }, () => ({ name: 'exec', state: 'done' }))), modo: 'history' })
    expect(masBtn(el)).toBeNull()
  })
})
