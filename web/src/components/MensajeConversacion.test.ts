import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import type { StackRow, StepRow } from '@/lib/toolStack'
import MensajeConversacion, { type Pila } from './MensajeConversacion.vue'

// Montado a mano (sin @vue/test-utils): lo que importa es el DOM que lee el lector de pantalla.
interface Props {
  quien: string
  propio: boolean
  texto: string
  adjuntos?: number
  escribiendo?: boolean
  progreso?: string | null
  aviso?: string | null
  avisoCallado?: boolean
  pila?: Pila | null
}

function mount(props: Partial<Props>) {
  const state = reactive<Props>({ quien: 'Fogar', propio: false, texto: '', ...props })
  const el = document.createElement('div')
  createApp({ render: () => h(MensajeConversacion, state) }).mount(el)
  return { el, state }
}

describe('MensajeConversacion: Markdown', () => {
  const md = '## Hecho\n\n- **uno**\n- [PR](https://h.example/p)\n\n```\n<b>x</b>\n```\n\n<img src=x onerror=alert(1)>'

  it('lo de Fogar se pinta formateado, con nodos y nunca como HTML', () => {
    const { el } = mount({ texto: md })
    expect(el.querySelector('h4')?.textContent).toBe('Hecho') // ## → h4: no compite con la página
    expect(el.querySelector('li strong')?.textContent).toBe('uno')
    const a = el.querySelector('a')!
    expect(a.getAttribute('href')).toBe('https://h.example/p')
    expect(a.getAttribute('rel')).toContain('noopener')
    expect(el.querySelector('pre code')?.textContent).toBe('<b>x</b>')
    expect(el.querySelector('img, b')).toBeNull()
    expect(el.textContent).toContain('<img src=x onerror=alert(1)>')
  })

  it('un mensaje con archivos lo dice, también sin texto (nunca una burbuja vacía)', () => {
    const { el, state } = mount({ propio: true, adjuntos: 1 })
    expect([...el.querySelectorAll('p')].slice(1).map((p) => p.textContent)).toEqual(['Archivo adjunto'])
    state.texto = 'mira'
    state.adjuntos = 3
    return nextTick().then(() =>
      expect([...el.querySelectorAll('p')].slice(1).map((p) => p.textContent)).toEqual(['3 archivos adjuntos', 'mira']),
    )
  })

  it('una respuesta que es solo un archivo no dice «(sin texto)», tampoco con sus pasos', () => {
    const paso: StepRow = { kind: 'step', step: 1, name: 'message', state: 'done', ms: null, since: 0, at: 0 } as StepRow
    for (const pila of [undefined, { rows: [paso], modo: 'history' as const }]) {
      expect(mount({ adjuntos: 1, pila }).el.textContent).not.toContain('(sin texto)')
      expect(mount({ pila }).el.textContent).toContain('(sin texto)')
    }
  })

  it('lo de la persona sale tal cual', () => {
    const { el } = mount({ propio: true, quien: 'Tú', texto: md })
    expect(el.querySelector('.texto')?.textContent).toBe(md)
    expect(el.querySelector('h4, li, a, pre')).toBeNull()
  })
})

describe('MensajeConversacion: el progreso', () => {
  it('before any text, the progress is the message itself (no lone caret), hidden from the reader', async () => {
    const { el, state } = mount({ escribiendo: true, progreso: null })
    expect(el.querySelector('[aria-live]')).toBeNull() // ConversacionView announces it, once
    expect(el.querySelector('.trabajando')?.textContent).toBe('Pensando…')
    expect(el.querySelector('.texto.escribiendo')).toBeNull()

    state.progreso = 'Ejecutando un comando…'
    await nextTick()
    const visual = el.querySelector('.trabajando')!
    expect(visual.textContent).toBe('Ejecutando un comando…')
    expect(visual.getAttribute('aria-hidden')).toBe('true')
    expect(el.querySelector('[aria-live]')).toBeNull()
  })

  it('once text arrives, the progress goes to a small line under it', async () => {
    const { el, state } = mount({ escribiendo: true, progreso: 'Pensando…' })
    state.texto = 'Hola'
    await nextTick()
    expect(el.querySelector('.trabajando')).toBeNull()
    expect(el.querySelector('.progreso')?.textContent).toBe('Pensando…')
  })

  it('when the reply ends, no progress line remains', async () => {
    const { el, state } = mount({ escribiendo: true, progreso: 'Pensando…', texto: 'Hola' })
    state.escribiendo = false
    await nextTick()
    expect(el.querySelector('.progreso, .trabajando')).toBeNull()
  })
})

describe('MensajeConversacion: the tool stack', () => {
  type All = { quien: string; propio: boolean; texto: string; hora?: string; escribiendo?: boolean; progreso?: string; pila?: Pila | null }
  function mountPila(props: Partial<All>) {
    const state = reactive<All>({ quien: 'Fogar', propio: false, texto: '', hora: '14:02', ...props })
    const el = document.createElement('div')
    createApp({ render: () => h(MensajeConversacion, state) }).mount(el)
    return { el, state }
  }
  const frame = () => new Promise((r) => requestAnimationFrame(() => r(null)))

  it('state 10: the line is there from turn_start («Pensando»), no old progress line nor lone caret; no time while live', async () => {
    const t0 = Date.now()
    const { el, state } = mountPila({ escribiendo: true, progreso: 'Pensando…', pila: { rows: [], modo: 'live', startedAt: t0 } })
    expect(el.querySelector('.pila .linea')?.textContent).toContain('Pensando')
    expect(el.querySelector('.trabajando, .progreso, .texto')).toBeNull()
    expect(el.querySelector('.hora')?.classList.contains('oculta')).toBe(true) // mounted, so turn_end adds no node to announce
    state.texto = 'La copia de anoche falló.'
    await nextTick()
    expect(el.querySelector('.texto')?.classList).toContain('llega')
    expect(el.querySelector('.progreso')).toBeNull()
    expect(el.querySelector('.pila')).not.toBeNull()
    // Below the reply: when the line changes or leaves, the text above it never moves.
    expect(el.querySelector('.texto')!.compareDocumentPosition(el.querySelector('.pila')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('state 11: a turn that ends with no steps loses its stack; the time appears', async () => {
    const t0 = Date.now()
    const { el, state } = mountPila({ escribiendo: true, texto: 'Hola', pila: { rows: [], modo: 'live', startedAt: t0 } })
    expect(el.querySelector('.pila')).not.toBeNull()
    state.escribiendo = false
    state.pila = { rows: [], modo: 'done', startedAt: t0, endedAt: t0 + 1200 }
    await nextTick()
    await frame()
    await frame()
    expect(el.querySelector('.pila')).toBeNull()
    expect(el.querySelector('.hora')?.textContent).toBe(' · 14:02')
    expect(el.querySelector('.hora')?.classList).toContain('llega')
  })

  it('history: a stack only with steps, and nothing moves in on mount', () => {
    expect(mountPila({ texto: 'Hecho' }).el.querySelector('.pila')).toBeNull()
    const { el } = mountPila({ texto: 'Hecho', pila: { rows: [{ kind: 'step', key: 's1', step: 1, name: 'exec', state: 'done', ms: null, since: 0, detail: null, input: null, output: null, at: 0 }], modo: 'history' } })
    expect(el.querySelector('.pila .linea')?.textContent).toContain('Ejecutando un comando')
    expect(el.querySelector('.llega, .fin')).toBeNull()
  })
})

describe('MensajeConversacion: each stack in its place', () => {
  const row = (key: string, place: number, state: StepRow['state'] = 'done'): StackRow =>
    ({ kind: 'step', key, step: Number(key.slice(1)), name: 'exec', state, ms: 500, since: 0, detail: null, input: null, output: null, at: place }) as StackRow
  /** The message as a strip: «T» for text, «S» for a stack, in document order. */
  const strip = (el: Element) =>
    [...el.querySelector('.mensaje')!.children].flatMap((c) => (c.classList.contains('pila') ? ['S'] : c.classList.contains('texto') ? ['T'] : []))

  it('steps before the reply go above it, steps after it below, in between at their place', () => {
    const texto = 'Miro la copia.\n\nYa está: falló anoche.'
    const pila = (rows: StackRow[]) => ({ rows, modo: 'history' as const })
    expect(strip(mount({ texto, pila: pila([row('s1', 0)]) }).el)).toEqual(['S', 'T'])
    expect(strip(mount({ texto, pila: pila([row('s1', texto.length)]) }).el)).toEqual(['T', 'S'])
    const mid = mount({ texto, pila: pila([row('s1', 0), row('s2', 14), row('s3', texto.length)]) }).el
    expect(strip(mid)).toEqual(['S', 'T', 'S', 'T', 'S'])
    expect([...mid.querySelectorAll('.texto')].map((t) => t.textContent?.trim())).toEqual(['Miro la copia.', 'Ya está: falló anoche.'])
  })

  it('live: «Pensando» becomes the first step in the same stack; one with text after it is done, the caret on the last text', async () => {
    const { el, state } = mount({ escribiendo: true, pila: { rows: [], modo: 'live', startedAt: Date.now() } })
    const first = el.querySelector('.pila')
    expect(first?.textContent).toContain('Pensando')
    state.pila = { rows: [row('s1', 0, 'running')], modo: 'live', startedAt: Date.now() }
    await nextTick()
    expect(el.querySelector('.pila')).toBe(first)
    expect(first?.classList).toContain('vivo')
    state.pila = { rows: [row('s1', 0)], modo: 'live', startedAt: Date.now() }
    state.texto = 'Listo.'
    await nextTick()
    expect(strip(el)).toEqual(['S', 'T'])
    expect(first?.classList).not.toContain('vivo')
    expect(el.querySelector('.texto')?.classList).toContain('escribiendo')
    state.pila = { rows: [row('s1', 0), row('s2', 6, 'running')], modo: 'live', startedAt: Date.now() }
    await nextTick()
    expect(strip(el)).toEqual(['S', 'T', 'S'])
    expect(el.querySelectorAll('.pila')[1]?.classList).toContain('vivo')
    expect(el.querySelector('.texto.escribiendo')).toBeNull() // a step runs after the text: its line says it
  })
})

describe('MensajeConversacion: the end notice', () => {
  it('is not read again when the end-of-turn sentence already says why', () => {
    const { el } = mount({ texto: 'algo', aviso: 'Se paró.', avisoCallado: true })
    expect(el.querySelector('.aviso')?.getAttribute('aria-live')).toBe('off')
    const otro = mount({ texto: 'algo', aviso: 'Se paró.' })
    expect(otro.el.querySelector('.aviso')?.hasAttribute('aria-live')).toBe(false)
  })
})
