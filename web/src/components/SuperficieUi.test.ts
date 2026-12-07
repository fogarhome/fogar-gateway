import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import type { UiAnswer, UiSurface } from '../lib/ui'
import SuperficieUi from './SuperficieUi.vue'

// La batería común del contrato (C5): todas las fixtures válidas, leídas del gateway, no copiadas.
// Rutas desde `web/` (donde corre vitest).
const DIR = join(process.cwd(), '../src/fogar_gateway/protocol/ui/fixtures/valid')
const FIXTURES = readdirSync(DIR)
  .filter((f) => f.endsWith('.json'))
  .sort()
  .map((f) => {
    const raw = JSON.parse(readFileSync(join(DIR, f), 'utf8'))
    const text = readFileSync(join(DIR, f.replace(/\.json$/, '.txt')), 'utf8').replace(/\n$/, '')
    return [f, { ...raw, text } as UiSurface] as const
  })

function mount(surface: UiSurface, props: { disabled?: boolean } = {}) {
  // En el documento: jsdom solo lanza `change` al pulsar una casilla conectada.
  const el = document.body.appendChild(document.createElement('div'))
  const answers: Array<[string, UiAnswer]> = []
  createApp({
    render: () => h(SuperficieUi, { surface, ...props, onAnswer: (id: string, a: UiAnswer) => answers.push([id, a]) }),
  }).mount(el)
  return Object.assign(el, { answers })
}

function ids(surface: UiSurface): string[] {
  return surface.blocks.flatMap((b) => [
    b.id,
    ...(b.type === 'card' && b.child ? [b.child.id] : []),
    ...(b.type === 'options' ? b.options.map((o) => o.value) : []),
    ...(b.type === 'card' && b.child?.type === 'options' ? b.child.options.map((o) => o.value) : []),
  ])
}

describe('SuperficieUi: las fixtures del contrato', () => {
  it('hay fixtures', () => {
    expect(FIXTURES.length).toBeGreaterThan(0)
  })

  it.each(FIXTURES)('%s se pinta en nativo, sin ids ni values', (_name, surface) => {
    const el = mount(surface)
    expect(el.querySelector('script, iframe, img, style')).toBeNull()
    for (const a of el.querySelectorAll('a')) {
      expect(a.getAttribute('href')).toMatch(/^https:\/\//)
      expect(a.nextElementSibling?.textContent).toContain(new URL(a.href).host) // el host, a la vista
    }
    for (const id of ids(surface)) expect(el.textContent).not.toContain(id)
    expect(el.innerHTML).toMatchSnapshot()
  })

  it.each(FIXTURES)('%s sin bloques enseña su texto tal cual', (_name, surface) => {
    const el = mount({ ...surface, blocks: [] })
    expect(el.querySelector('.texto')!.textContent).toBe(surface.text)
    expect(el.querySelector('strong, em, code, a, ul, ol')).toBeNull()
  })
})

// Contestar (fase C2): el bloque emite su respuesta; lo contestado sale marcado y desactivado.
const OPTS = { type: 'options', id: 'b-opt', prompt: '¿Hora?', options: [{ value: 'v14', label: '14:00' }, { value: 'v21', label: '21:00' }] }
const surf = (blocks: object[], answers: Record<string, string[]> = {}) =>
  ({ v: 1, surfaceId: 's1', text: 't', answers, blocks }) as UiSurface
const buttons = (el: Element) => [...el.querySelectorAll('button')]

describe('SuperficieUi: contestar', () => {
  it('una opción emite su value; nunca lo enseña', () => {
    const el = mount(surf([OPTS]))
    buttons(el).find((b) => b.textContent!.trim() === '21:00')!.click()
    expect(el.answers).toEqual([['b-opt', { values: ['v21'] }]])
    expect(el.textContent).not.toContain('v21')
  })

  it('aprobar y rechazar, también dentro de una tarjeta', () => {
    const el = mount(surf([{ type: 'card', id: 'c', title: 'T', child: { type: 'approval', id: 'b-apr', title: '¿Pago?' } }]))
    buttons(el).find((b) => b.textContent === 'Rechazar')!.click()
    expect(el.answers).toEqual([['b-apr', { decision: 'reject' }]])
  })

  it('varias: marca y envía en el orden de las opciones', async () => {
    const el = mount(surf([{ ...OPTS, multiSelect: true }]))
    const send = buttons(el).find((b) => b.textContent!.trim() === 'Enviar')!
    expect(send.disabled).toBe(true)
    const boxes = [...el.querySelectorAll<HTMLInputElement>('input[type=checkbox]')]
    boxes[1]!.click()
    boxes[0]!.click()
    await nextTick()
    send.click()
    expect(el.answers).toEqual([['b-opt', { values: ['v14', 'v21'] }]])
  })

  it('lo contestado sale marcado y desactivado', () => {
    const el = mount(surf([OPTS, { type: 'approval', id: 'b-apr', title: '¿Pago?' }], { 'b-opt': ['v14'], 'b-apr': ['approve'] }))
    const opts = buttons(el)
    expect(opts.map((b) => b.getAttribute('aria-pressed'))).toEqual(['true', 'false'])
    expect([...el.querySelectorAll('fieldset')].every((f) => f.disabled)).toBe(true)
    expect(el.textContent).toContain('Contestado: 14:00')
    expect(el.textContent).toContain('Aprobado')
    expect(buttons(el).some((b) => b.textContent === 'Aprobar')).toBe(false)
  })

  it('desactivada (sin conexión u otra respuesta en marcha): no emite', () => {
    const el = mount(surf([OPTS]), { disabled: true })
    expect(el.querySelector('fieldset')!.disabled).toBe(true)
    buttons(el)[0]!.click()
    expect(el.answers).toEqual([])
  })
})

describe('el panel nunca pinta HTML del agente', () => {
  it.each(['components/SuperficieUi.vue', 'components/BloqueUi.vue', 'components/MarkdownUi.ts', 'lib/ui.ts'])(
    '%s',
    (file) => {
      const src = readFileSync(join(process.cwd(), 'src', file), 'utf8')
      expect(src).not.toMatch(/v-html|innerHTML|insertAdjacentHTML|outerHTML/)
    },
  )
})
