import { expect, it } from 'vitest'

// Regla del panel (web/README.md): nada se pinta como HTML. Recorre el código (no los tests).
const sources = import.meta.glob(['./**/*.{vue,ts,js}', '!./**/*.test.ts'], {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

it('ningún fichero del panel usa v-html, innerHTML, outerHTML ni insertAdjacentHTML', () => {
  expect(Object.keys(sources).length).toBeGreaterThan(20)
  const offenders = Object.entries(sources)
    .filter(([, code]) => /v-html|innerHTML|outerHTML|insertAdjacentHTML/.test(code))
    .map(([path]) => path)
  expect(offenders).toEqual([])
})
