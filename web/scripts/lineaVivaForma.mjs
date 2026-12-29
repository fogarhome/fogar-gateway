// Regenerates src/lib/lineaVivaForma.json: the result of the engine's build(N) (the sampled word «Fogar»),
// computed in a real browser because it needs SVG getPointAtLength (Node and jsdom have none).
// Run it whenever the fogar-brand block of src/lib/lineaViva.js is re-copied:
//   node scripts/lineaVivaForma.mjs            (CHROME=/path/to/chrome to pick the browser)
// src/lib/lineaVivaForma.test.ts fails while the JSON is stale.
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const lib = new URL('../src/lib/', import.meta.url)
const src = readFileSync(new URL('lineaViva.js', lib), 'utf8')
// Everything build(N) depends on: from the first line of the copied block to the line that uses it.
const start = src.indexOf('const SVGNS=')
const end = src.indexOf('const B=', start)
if (start < 0 || end < 0) throw new Error('lineaViva.js: copied block not found (const SVGNS= … const B=)')
const code = src.slice(start, end)
const source = createHash('sha256').update(code).digest('hex')

const dir = mkdtempSync(join(tmpdir(), 'linea-viva-'))
try {
  const page = join(dir, 'build.html')
  writeFileSync(page, `<pre id="out"></pre><script>(() => {\n${code}\ndocument.getElementById('out').textContent = JSON.stringify(build(N))\n})()</script>`)
  const dom = execFileSync(process.env.CHROME ?? 'google-chrome',
    ['--headless=new', '--disable-gpu', `--user-data-dir=${join(dir, 'profile')}`, '--dump-dom', `file://${page}`],
    { encoding: 'utf8', maxBuffer: 1 << 26, stdio: ['ignore', 'pipe', 'ignore'] })
  const built = JSON.parse(/<pre id="out">(.*?)<\/pre>/s.exec(dom)[1])
  // JSON.stringify prints the shortest exact form of each double: the engine reads back the same numbers.
  writeFileSync(new URL('lineaVivaForma.json', lib), JSON.stringify({ source, ...built }) + '\n')
  console.log(`lineaVivaForma.json: ${built.pts.length} points, source ${source.slice(0, 12)}`)
} finally {
  rmSync(dir, { recursive: true, force: true })
}
