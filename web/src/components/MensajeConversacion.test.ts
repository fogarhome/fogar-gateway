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

describe('MensajeConversacion: el progreso', () => {
  it('lo enseña en una línea visual oculta al lector y no lleva región viva propia', async () => {
    const { el, state } = mount({ escribiendo: true, progreso: null })
    expect(el.querySelector('[aria-live]')).toBeNull() // lo anuncia ConversacionView, una sola vez
    expect(el.querySelector('.progreso')).toBeNull()

    state.progreso = 'Pensando…'
    await nextTick()
    const visual = el.querySelector('.progreso')!
    expect(visual.textContent).toBe('Pensando…')
    expect(visual.getAttribute('aria-hidden')).toBe('true')
    expect(el.querySelector('[aria-live]')).toBeNull()
  })

  it('al terminar la respuesta la línea visible desaparece', async () => {
    const { el, state } = mount({ escribiendo: true, progreso: 'Pensando…' })
    state.escribiendo = false
    await nextTick()
    expect(el.querySelector('.progreso')).toBeNull()
  })
})
