// Superficies de UI del chat (`fogar.ui` v1, docs/client-protocol.md §20). El contrato es
// `src/fogar_gateway/protocol/ui/`: el gateway ya valida y limpia; aquí solo se pinta.
// El markdown es un subconjunto y se convierte en un árbol, nunca en HTML.

export type Tone = 'neutral' | 'info' | 'success' | 'warning' | 'danger'
export type StepStatus = 'pending' | 'in_progress' | 'completed'

export type UiLeaf =
  | { type: 'markdown'; id: string; text: string }
  | {
      type: 'options'
      id: string
      prompt: string
      multiSelect?: boolean
      options: { value: string; label: string }[]
    }
  | { type: 'approval'; id: string; title: string; detail?: string }
  | { type: 'steps'; id: string; title?: string; items: { label: string; status: StepStatus }[] }

export type UiBlock = UiLeaf | { type: 'card'; id: string; title: string; tone?: Tone; child?: UiLeaf }

export interface UiSurface {
  v: 1
  surfaceId: string
  /** Respaldo en texto plano: se enseña cuando `blocks` viene vacío. Nunca como markdown. */
  text: string
  /** Lo escribe el gateway: `blockId` → lo elegido (`value`s, o `approve`/`reject`). Contestado = desactivado. */
  answers?: Record<string, string[]>
  blocks: UiBlock[]
}

/** La respuesta a un bloque: `values` para un `options`, `decision` para un `approval`. */
export type UiAnswer = { values: string[] } | { decision: 'approve' | 'reject' }

/** Lo que el panel anuncia en `capabilities`: pinta los cinco bloques. */
export const UI_CAPABILITIES = ['ui1-markdown', 'ui1-options', 'ui1-approval', 'ui1-steps', 'ui1-card']

export type Inline =
  | { t: 'text'; v: string }
  | { t: 'code'; v: string }
  | { t: 'strong' | 'em'; c: Inline[] }
  | { t: 'link'; c: Inline[]; href: string; host: string }

export type MdBlock = { t: 'p'; c: Inline[] } | { t: 'ul' | 'ol'; items: Inline[][] }

// Lo mismo que admite el schema: https y host ASCII, sin usuario. Un enlace que no encaje se queda en texto.
const LINK_TARGET = 'https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:[/?#][^\\s)]*)?'
const INLINE = new RegExp(
  '`([^`\\n]+)`|\\*\\*(.+?)\\*\\*|\\*([^*\\n]+)\\*|(?<![A-Za-z0-9])_([^_\\n]+)_(?![A-Za-z0-9])|\\[([^\\]\\n]+)\\]\\((' + LINK_TARGET + ')\\)',
  'g',
)

function hostOf(href: string): string | null {
  try {
    return new URL(href).host
  } catch {
    return null
  }
}

/** El texto de un renglón como nodos en línea: código, negrita, cursiva y enlaces https. El texto de
 *  un enlace no admite `]`, así que nunca lleva otro enlace dentro. */
export function parseInline(text: string): Inline[] {
  const out: Inline[] = []
  let last = 0
  for (const m of text.matchAll(INLINE)) {
    const [whole, code, strong, em1, em2, label, href] = m
    const em = em1 ?? em2
    if (m.index > last) out.push({ t: 'text', v: text.slice(last, m.index) })
    if (code !== undefined) out.push({ t: 'code', v: code })
    else if (strong !== undefined) out.push({ t: 'strong', c: parseInline(strong) })
    else if (em !== undefined) out.push({ t: 'em', c: parseInline(em) })
    else if (label !== undefined && href !== undefined) {
      const host = hostOf(href)
      // Una URL que el navegador no entiende (`https://999.1.1.1`) se queda en texto, sin romper el bloque.
      out.push(host ? { t: 'link', c: parseInline(label), href, host } : { t: 'text', v: whole })
    }
    last = m.index + whole.length
  }
  if (last < text.length) out.push({ t: 'text', v: text.slice(last) })
  return out
}

const BULLET = /^\s*[-*+]\s+(.*)$/
const NUMBER = /^\s*\d{1,9}[.)]\s+(.*)$/

/** Párrafos (separados por una línea en blanco) y listas con viñetas o numeradas. */
export function parseMarkdown(text: string): MdBlock[] {
  const out: MdBlock[] = []
  let para: string[] = []
  const flush = () => {
    if (para.length) out.push({ t: 'p', c: parseInline(para.join('\n')) })
    para = []
  }
  for (const line of text.split('\n')) {
    const item = BULLET.exec(line) ?? NUMBER.exec(line)
    if (item) {
      flush()
      const t = BULLET.test(line) ? 'ul' : 'ol'
      const prev = out[out.length - 1]
      const it = parseInline(item[1] ?? '')
      if (prev && prev.t === t) prev.items.push(it)
      else out.push({ t, items: [it] })
    } else if (line.trim() === '') flush()
    else para.push(line)
  }
  flush()
  return out
}
