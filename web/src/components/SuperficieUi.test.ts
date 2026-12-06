import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { createApp, h } from 'vue'
import type { UiSurface } from '../lib/ui'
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

function mount(surface: UiSurface) {
  const el = document.createElement('div')
  createApp({ render: () => h(SuperficieUi, { surface }) }).mount(el)
  return el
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

describe('el panel nunca pinta HTML del agente', () => {
  it.each(['components/SuperficieUi.vue', 'components/BloqueUi.vue', 'components/MarkdownUi.ts', 'lib/ui.ts'])(
    '%s',
    (file) => {
      const src = readFileSync(join(process.cwd(), 'src', file), 'utf8')
      expect(src).not.toMatch(/v-html|innerHTML|insertAdjacentHTML|outerHTML/)
    },
  )
})
