import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import MensajeConversacion from './MensajeConversacion.vue'

// Montado a mano (sin @vue/test-utils): lo que importa es el DOM que lee el lector de pantalla.
interface Props {
  quien: string
  propio: boolean
  texto: string
  escribiendo?: boolean
  progreso?: string | null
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
