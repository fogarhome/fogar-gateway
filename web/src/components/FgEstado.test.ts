import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h } from 'vue'
import FgEstado, { type EstadoTono } from './FgEstado.vue'

const apps: ReturnType<typeof createApp>[] = []
afterEach(() => {
  apps.splice(0).forEach((a) => a.unmount())
  document.body.replaceChildren()
})
function mount(props: { tono: EstadoTono; texto?: string; callado?: boolean; hueco?: boolean }) {
  const el = document.createElement('div')
  document.body.append(el)
  const app = createApp({ render: () => h(FgEstado, props) })
  apps.push(app)
  app.mount(el)
  return el
}

// docs/ui/status-marks.md: only a failure has a mark; the rest is the phrase.
describe('FgEstado', () => {
  it('only «bad» draws the broken arch; ok, warn and off are the phrase alone', () => {
    expect(mount({ tono: 'bad', texto: 'No responde' }).querySelector('svg')).not.toBeNull()
    for (const tono of ['ok', 'warn', 'off'] as const) expect(mount({ tono, texto: 'x' }).querySelector('svg')).toBeNull()
  })
  it('«callado» keeps an ok phrase for the screen reader only', () => {
    expect(mount({ tono: 'ok', texto: 'Activa', callado: true }).querySelector('.frase')?.classList.contains('fg-solo-lector')).toBe(true)
    expect(mount({ tono: 'off', texto: 'Desactivada', callado: true }).querySelector('.frase')?.classList.contains('fg-solo-lector')).toBe(false)
  })
  it('«hueco» reserves the slot when there is no mark', () => {
    expect(mount({ tono: 'ok', texto: 'Voz', hueco: true }).querySelector('.hueco')).not.toBeNull()
  })
})
