import { createHash } from 'node:crypto'
import { describe, expect, it } from 'vitest'
import src from './lineaViva.js?raw'
import forma from './lineaVivaForma.json'

// The engine draws from lineaVivaForma.json instead of running build(N) (SVG sampling, ~600 ms per mount).
// The JSON can only be generated in a real browser: `node scripts/lineaVivaForma.mjs`.
describe('lineaVivaForma.json', () => {
  it('was generated from the current copy of the engine', () => {
    const start = src.indexOf('const SVGNS=')
    const code = src.slice(start, src.indexOf('const B=', start))
    const hash = createHash('sha256').update(code).digest('hex')
    expect(hash, 'stale: run `node scripts/lineaVivaForma.mjs`').toBe(forma.source)
  })

  it('is what the engine uses', () => {
    expect(src).toContain('const B=FORMA,')
    expect(forma.pts).toHaveLength(600)
    expect(forma.idx.tail[1]).toBe(599)
  })
})
