import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import MensajeConversacion, { type Pila } from './MensajeConversacion.vue'

// Montado a mano (sin @vue/test-utils): lo que importa es el DOM que lee el lector de pantalla.
interface Props {
  quien: string
  propio: boolean
  texto: string
  escribiendo?: boolean
  progreso?: string | null
  aviso?: string | null
  avisoCallado?: boolean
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
    const { el } = mountPila({ texto: 'Hecho', pila: { rows: [{ kind: 'step', key: 's1', step: 1, name: 'exec', state: 'done', ms: null, since: 0 }], modo: 'history' } })
    expect(el.querySelector('.pila .linea')?.textContent).toContain('1 paso')
    expect(el.querySelector('.llega, .fin')).toBeNull()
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
