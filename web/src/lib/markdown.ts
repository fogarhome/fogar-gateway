// El Markdown de los mensajes de Fogar como un árbol de nodos, nunca como HTML: lo pinta
// `components/MarkdownTexto.ts` con `h()`. Base: el parser de la fase B de `feature/chat-ui`
// (`lib/ui.ts`), ampliado con títulos, código en bloque, tablas, citas, separadores y URLs sueltas.
// Fuera a propósito: HTML, imágenes, listas anidadas y tachado. Lo que no encaja se queda en texto.

export type Inline =
  | { t: 'text'; v: string }
  | { t: 'code'; v: string }
  | { t: 'strong' | 'em'; c: Inline[] }
  /** `bare`: una URL suelta (el texto es la propia URL, no hace falta enseñar su host aparte). */
  | { t: 'link'; c: Inline[]; href: string; host: string; bare?: boolean }

export type MdBlock =
  | { t: 'p'; c: Inline[] }
  | { t: 'h'; level: number; c: Inline[] }
  | { t: 'ul'; items: Inline[][] }
  | { t: 'ol'; items: Inline[][]; start: number }
  | { t: 'code'; v: string }
  | { t: 'quote'; c: MdBlock[] }
  | { t: 'table'; head: Inline[][]; rows: Inline[][][] }
  | { t: 'hr' }

// Solo https y host ASCII, sin usuario. Un enlace que no encaje se queda en texto.
const LINK_TARGET = 'https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:[/?#][^\\s)]*)?'
// Una URL suelta no se come el `)` ni el `]` de alrededor; la puntuación final se le quita después.
// Con usuario (`https://u@h`) no es un enlace: ni la URL entera ni un trozo.
const BARE_URL = '(?<![\\w/@.-])https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:[/?#][^\\s<>()\\[\\]]*)?(?![@\\w.:-])'
const INLINE = new RegExp(
  '`([^`\\n]+)`' +
    // Sin `[` dentro y con tope: `[[[[…` sin cerrar no prueba cada `[` hasta el final de la línea.
    '|\\[([^\\[\\]\\n]{1,500})\\]\\((' + LINK_TARGET + ')\\)' +
    '|(' + BARE_URL + ')' +
    '|\\*\\*(.+?)\\*\\*' +
    '|\\*(?![\\s*])([^*\\n]+?)(?<!\\s)\\*' +
    '|(?<![A-Za-z0-9])_([^_\\n]+)_(?![A-Za-z0-9])',
  'g',
)
const TRAILING_PUNCT = /[.,;:!?'"]+$/

function hostOf(href: string): string | null {
  try {
    return new URL(href).host
  } catch {
    return null
  }
}

/** El texto de un renglón como nodos en línea: código, enlaces https (con `[texto](url)` o
 *  sueltos), negrita y cursiva. El texto de un enlace se lee con `links = false`: nunca hay un enlace
 *  dentro de otro (uno de dentro podría llevar a otro sitio que el host que se enseña al lado). */
export function parseInline(text: string, links = true): Inline[] {
  const out: Inline[] = []
  let last = 0
  const push = (v: string) => {
    if (!v) return
    const prev = out[out.length - 1]
    if (prev?.t === 'text') prev.v += v
    else out.push({ t: 'text', v })
  }
  for (const m of text.matchAll(INLINE)) {
    const [whole, code, label, href, bare, strong, em1, em2] = m
    const em = em1 ?? em2
    push(text.slice(last, m.index))
    let end = m.index + whole.length
    if (code !== undefined) out.push({ t: 'code', v: code })
    else if (!links && (label !== undefined || bare !== undefined)) push(whole)
    else if (label !== undefined && href !== undefined) {
      const host = hostOf(href)
      // Una URL que el navegador no entiende (`https://999.1.1.1`) se queda en texto.
      if (host) out.push({ t: 'link', c: parseInline(label, false), href, host })
      else push(whole)
    } else if (bare !== undefined) {
      const url = bare.replace(TRAILING_PUNCT, '')
      end = m.index + url.length
      const host = hostOf(url)
      if (host) out.push({ t: 'link', c: [{ t: 'text', v: url }], href: url, host, bare: true })
      else push(url)
    } else if (strong !== undefined) out.push({ t: 'strong', c: parseInline(strong, links) })
    else if (em !== undefined) out.push({ t: 'em', c: parseInline(em, links) })
    last = end
  }
  push(text.slice(last))
  return out
}

const BULLET = /^\s{0,3}[-*+]\s+(.*)$/
const NUMBER = /^\s{0,3}(\d{1,9})[.)]\s+(.*)$/
const FENCE = /^\s{0,3}(`{3,}|~{3,})/
// Sin `\s+(.*?)\s*$`: con miles de espacios eso es cuadrático. Las `#` de cierre se quitan en `heading`.
const HEADING = /^\s{0,3}(#{1,6})(?:\s+(.*))?$/
const QUOTE = /^\s{0,3}>\s?(.*)$/
const HR = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/
const SEP_CELL = /^:?-+:?$/
/** Las líneas más largas van como texto, sin pasar por ninguna regex: el mensaje lo escribe un modelo
 *  que puede estar bajo inyección de prompts, y se vuelve a analizar entero con cada trozo que llega. */
const MAX_LINE = 2000
/** Citas dentro de citas: a partir de aquí, el resto va como texto (sin recursión sin fondo). */
const MAX_QUOTE_DEPTH = 3

/** El texto de un título sin las `#` de cierre (`## Hecho ##`), sin regex. */
function headingText(raw: string): string {
  let s = raw.trimEnd()
  let end = s.length
  while (end > 0 && s[end - 1] === '#') end--
  if (end === 0 || /\s/.test(s[end - 1]!)) s = s.slice(0, end).trimEnd()
  return s
}

function cells(line: string): string[] {
  let s = line.trim()
  if (s.startsWith('|')) s = s.slice(1)
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1)
  return s.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'))
}

/** Bloques: párrafos (separados por una línea en blanco), títulos, listas, código con ``` o ~~~,
 *  tablas con su fila separadora, citas `>` y separadores `---`. Un bloque de código sin cerrar llega
 *  hasta el final (la respuesta aún se está escribiendo). */
export function parseMarkdown(text: string, depth = 0): MdBlock[] {
  const out: MdBlock[] = []
  const lines = text.split('\n')
  let para: string[] = []
  const flush = () => {
    if (para.length) out.push({ t: 'p', c: parseInline(para.join('\n')) })
    para = []
  }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!
    const fence = FENCE.exec(line)
    if (fence) {
      flush()
      const marker = fence[1]!
      const body: string[] = []
      // Cierra una línea con solo el marcador (``` o más); ```python dentro del bloque es contenido.
      const closes = (l: string) => l.trim().startsWith(marker) && /^[`~]+$/.test(l.trim())
      while (++i < lines.length && !closes(lines[i]!)) body.push(lines[i]!)
      out.push({ t: 'code', v: body.join('\n') })
      continue
    }
    if (line.trim() === '') {
      flush()
      continue
    }
    if (line.length > MAX_LINE) {
      flush()
      out.push({ t: 'p', c: [{ t: 'text', v: line }] })
      continue
    }
    const heading = HEADING.exec(line)
    if (heading) {
      flush()
      out.push({ t: 'h', level: heading[1]!.length, c: parseInline(headingText(heading[2] ?? '')) })
      continue
    }
    if (HR.test(line)) {
      flush()
      out.push({ t: 'hr' })
      continue
    }
    if (QUOTE.test(line) && depth < MAX_QUOTE_DEPTH) {
      flush()
      const body: string[] = []
      for (; i < lines.length; i++) {
        const q = QUOTE.exec(lines[i]!)
        if (!q) break
        body.push(q[1]!)
      }
      i--
      out.push({ t: 'quote', c: parseMarkdown(body.join('\n'), depth + 1) })
      continue
    }
    const next = lines[i + 1]
    if (line.includes('|') && next !== undefined && next.length <= MAX_LINE && next.includes('-')) {
      const head = cells(line)
      const sep = cells(next)
      if (sep.length === head.length && sep.every((c) => SEP_CELL.test(c))) {
        flush()
        const rows: Inline[][][] = []
        for (i += 2; i < lines.length && lines[i]!.includes('|') && lines[i]!.trim() !== '' && lines[i]!.length <= MAX_LINE; i++) {
          const row = cells(lines[i]!).slice(0, head.length)
          while (row.length < head.length) row.push('')
          rows.push(row.map((c) => parseInline(c)))
        }
        i--
        out.push({ t: 'table', head: head.map((c) => parseInline(c)), rows })
        continue
      }
    }
    const bullet = BULLET.exec(line)
    const number = bullet ? null : NUMBER.exec(line)
    if (bullet || number) {
      flush()
      const prev = out[out.length - 1]
      const it = parseInline((bullet ? bullet[1] : number![2]) ?? '')
      if (bullet) {
        if (prev?.t === 'ul') prev.items.push(it)
        else out.push({ t: 'ul', items: [it] })
      } else if (prev?.t === 'ol') prev.items.push(it)
      // Una lista que sigue tras un bloque de código conserva su número (`2.` después de `1.`).
      else out.push({ t: 'ol', items: [it], start: Number(number![1]) })
      continue
    }
    para.push(line)
  }
  flush()
  return out
}
