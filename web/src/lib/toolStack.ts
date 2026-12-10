import type { Approval, ApprovalOutcome } from './approvals'
import { ownText, TOOL_STEP, TOOL_TYPE } from './labels'

// The tool stack (docs/ui/tool-stack.md): what Fogar did to produce a reply, as rows (steps from
// `turn_step` or the history's `steps`, and approvals resolved during the turn), the 10-row cut, the
// summary line, durations and every sentence a screen reader hears. No Vue: `ToolStack.vue` paints it.

export type StepState = 'running' | 'done' | 'failed'
export interface StepRow {
  kind: 'step'
  key: string
  step: number
  name: string | null
  state: StepState
  /** Measured by the gateway; `null` while running and in history. */
  ms: number | null
  /** Client clock (ms) when this browser first saw it: the live counter of a running step. */
  since: number
  /** What the call did (5.10): one line (the command, the query, the path…), its input and its output. */
  detail: string | null
  input: string | null
  output: string | null
  /** Where it happened in the reply's text (its length then, UTF-16 units): the stack goes there. */
  at: number
}
export interface ApprovalRow {
  kind: 'approval'
  key: string
  id: string
  title: string
  decision: ApprovalOutcome
  by: string | null
  at: number
}
export type StackRow = StepRow | ApprovalRow
/** `live`: the turn is open; `done`: it ended here; `history`: reopened (no times at all). */
export type StackMode = 'live' | 'done' | 'history'
/** What a row shows: a step still `running` once its turn is over did not finish. */
export type RowState = StepState | 'unfinished' | 'approval'

export const ROW_CAP = 10

const STATES = new Set<string>(['running', 'done', 'failed'])

const text = (v: unknown): string | null => (typeof v === 'string' && v ? v : null)
const offset = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : 0)

/** Applies a `turn_step` to a turn's rows: a repeated `step` updates its row in place. A new one is
 * placed at `textLength`, how much of the reply had arrived when it started. */
export function applyStep(rows: StackRow[], msg: Record<string, unknown>, now: number, textLength = 0): boolean {
  const { step, state } = msg
  if (typeof step !== 'number' || !Number.isInteger(step) || step < 1 || typeof state !== 'string' || !STATES.has(state)) return false
  const name = typeof msg.name === 'string' ? msg.name : null
  const ms = typeof msg.ms === 'number' && Number.isFinite(msg.ms) && msg.ms >= 0 ? msg.ms : null
  const row = rows.find((r): r is StepRow => r.kind === 'step' && r.step === step)
  const call = { detail: text(msg.detail) ?? row?.detail ?? null, input: text(msg.input) ?? row?.input ?? null, output: text(msg.output) ?? row?.output ?? null }
  if (row) Object.assign(row, { name, state, ms, ...call })
  else rows.push({ kind: 'step', key: `s${step}`, step, name, state: state as StepState, ms, since: now, ...call, at: textLength })
  return true
}

/** The rows of a history message (`steps: [{name, state, detail, input, output, at}]`, `done`/`failed` only). */
export function historyRows(steps: unknown): StepRow[] {
  if (!Array.isArray(steps)) return []
  return steps.flatMap((s: Record<string, unknown> | null, i) =>
    s && (s.state === 'done' || s.state === 'failed')
      ? [{
          kind: 'step' as const, key: `s${i + 1}`, step: i + 1, name: text(s.name), state: s.state, ms: null, since: 0,
          detail: text(s.detail), input: text(s.input), output: text(s.output), at: offset(s.at),
        }]
      : [],
  )
}

/** A resolved approval as a row of the open turn's stack, at `textLength` of the reply. */
export function approvalRow(a: Pick<Approval, 'id' | 'title' | 'outcome' | 'by'>, textLength = 0): ApprovalRow {
  return { kind: 'approval', key: `a-${a.id}`, id: a.id, title: a.title, decision: a.outcome ?? 'resolved', by: a.by, at: textLength }
}

/** A piece of a reply, in order: its text, or a stack of the steps that happened at that point. */
export type ReplyPiece = { kind: 'text'; key: string; text: string } | { kind: 'steps'; key: string; rows: StackRow[]; at: number }

/**
 * The reply cut where its steps happened (5.10): steps before any text go above it, steps after it
 * below, and those in between at their place. Steps at the same point make one stack. Stacks are keyed
 * by their order (`g0`, `g1`…): steps only ever arrive further on, so a stack keeps its key.
 */
export function replyPieces(text: string, rows: StackRow[]): ReplyPiece[] {
  const groups = new Map<number, StackRow[]>()
  for (const r of rows) {
    const at = Math.min(r.at, text.length)
    groups.set(at, [...(groups.get(at) ?? []), r])
  }
  const pieces: ReplyPiece[] = []
  let from = 0
  for (const at of [...groups.keys()].sort((a, b) => a - b)) {
    const chunk = text.slice(from, at)
    if (chunk.trim()) pieces.push({ kind: 'text', key: `x${from}`, text: chunk })
    pieces.push({ kind: 'steps', key: `g${pieces.filter((p) => p.kind === 'steps').length}`, rows: groups.get(at)!, at })
    from = at
  }
  const rest = text.slice(from)
  if (rest.trim() || !pieces.length) pieces.push({ kind: 'text', key: `x${from}`, text: rest })
  return pieces
}

export function rowState(row: StackRow, mode: StackMode): RowState {
  if (row.kind === 'approval') return 'approval'
  return row.state === 'running' && mode !== 'live' ? 'unfinished' : row.state
}

// ── Names ─────────────────────────────────────────────────────────────────

const lookup = (texts: Record<string, string>, name: string) => ownText(texts, name) ?? ownText(texts, name.toLowerCase())

/** A tool of a server (`<server>__<tool>`, also `mcp__<server>__<tool>`): its server, readable, and
 * the tool's own name; `null` for a plain name. */
export function serverTool(name: string | null): { server: string; tool: string } | null {
  const parts = name?.split('__').filter(Boolean) ?? []
  if (parts.length < 2) return null
  const tool = parts.pop()!
  if (parts.length > 1 && parts[0]!.toLowerCase() === 'mcp') parts.shift()
  const server = parts.join(' ').replace(/[_-]+/g, ' ').trim()
  return { server: server.charAt(0).toUpperCase() + server.slice(1), tool }
}

/** The step's phrase, the same gerund live and finished: «Buscando en la web», «Usando Obsidian»,
 * «Usando toolsearch». Never «una herramienta externa»: a tool always says its name. */
export function stepPhrase(name: string | null): string {
  if (name?.startsWith('tv_')) return 'Usando la tele'
  if (name?.startsWith('ha_')) return 'Usando la casa'
  if (name == null) return 'Usando una herramienta'
  return lookup(TOOL_STEP, name) ?? `Usando ${cutAtWord(serverTool(name)?.server ?? name, 40)}`
}

/** The step's kind in the summary («memoria», «tele», «obsidian»). */
export function stepType(name: string | null): string {
  if (name?.startsWith('tv_')) return 'tele'
  if (name?.startsWith('ha_')) return 'casa'
  if (name == null) return 'herramientas'
  return lookup(TOOL_TYPE, name) ?? (serverTool(name)?.server ?? name).toLowerCase()
}

/** The step's second line: a server tool's own name and what the call did («vault_read · notas/hoy.md»);
 * `null` when there is nothing to add. `full` is the uncut text (`title`). */
export function stepSub(row: Pick<StepRow, 'name' | 'detail'>): { short: string; full: string } | null {
  const full = [serverTool(row.name)?.tool, row.detail].filter(Boolean).join(' · ')
  return full ? { full, short: cutAtWord(full, 80) } : null
}

function cutAtWord(text: string, max: number): string {
  if (text.length <= max) return text
  const space = text.lastIndexOf(' ', max)
  return `${text.slice(0, space > max / 2 ? space : max).trimEnd()}…`
}

// ── Durations (es-ES) ─────────────────────────────────────────────────────

const ONE_DECIMAL = new Intl.NumberFormat('es-ES', { maximumFractionDigits: 1 })
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`
const valid = (s: number | null): s is number => s != null && Number.isFinite(s) && s >= 0

/** Whole seconds and up: «12 s», «4 min 12 s», «1 h 5 min» (hours round to minutes). */
function longText(t: number): string {
  if (t < 60) return `${t} s`
  if (t < 3600) return t % 60 ? `${Math.floor(t / 60)} min ${t % 60} s` : `${t / 60} min`
  const m = Math.round(t / 60)
  return m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m / 60} h`
}

/** A finished duration: «<0,1 s», «1,8 s», «5 s», «12 s», «4 min 12 s»; «—» when unknown. */
export function durationText(seconds: number | null): string {
  if (!valid(seconds)) return '—'
  if (seconds < 0.1) return '<0,1 s'
  if (seconds < 9.95) return `${ONE_DECIMAL.format(seconds)} s`
  return longText(Math.round(seconds))
}

/** The same for a screen reader: «1,8 segundos», «1 segundo», «4 minutos y 12 segundos»; '' when unknown. */
export function durationSpoken(seconds: number | null): string {
  if (!valid(seconds)) return ''
  if (seconds < 0.1) return 'menos de 0,1 segundos'
  if (seconds < 9.95) {
    const n = ONE_DECIMAL.format(seconds)
    return n === '1' ? '1 segundo' : `${n} segundos`
  }
  const t = Math.round(seconds)
  if (t < 60) return plural(t, 'segundo', 'segundos')
  if (t < 3600) return plural(Math.floor(t / 60), 'minuto', 'minutos') + (t % 60 ? ` y ${plural(t % 60, 'segundo', 'segundos')}` : '')
  const m = Math.round(t / 60)
  return plural(Math.floor(m / 60), 'hora', 'horas') + (m % 60 ? ` y ${plural(m % 60, 'minuto', 'minutos')}` : '')
}

/** A live counter: whole seconds, floored, empty below one second (never «0 s»). */
export function liveDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 1) return ''
  return longText(Math.floor(seconds))
}

// ── The cut ───────────────────────────────────────────────────────────────

const RANK = { failed: 0, approval: 1, running: 2, done: 3 } as const

/**
 * The rows shown collapsed-or-not before «Ver N pasos más». Up to 10 all show; over 10, failures,
 * then approvals, then running steps go first and done ones fill what is left. Original order kept.
 * The same call live and finished, so both views always agree.
 */
export function visibleRows(rows: StackRow[]): { visible: StackRow[]; hidden: StackRow[] } {
  if (rows.length <= ROW_CAP) return { visible: rows, hidden: [] }
  const rank = (r: StackRow) => RANK[r.kind === 'approval' ? 'approval' : r.state]
  const keep = new Set(
    rows
      .map((r, i) => [rank(r), i] as const)
      .sort((a, b) => a[0] - b[0] || a[1] - b[1])
      .slice(0, ROW_CAP)
      .map(([, i]) => i),
  )
  return { visible: rows.filter((_, i) => keep.has(i)), hidden: rows.filter((_, i) => !keep.has(i)) }
}

const pasos = (n: number) => plural(n, 'paso', 'pasos')
const fallidos = (n: number) => plural(n, 'fallido', 'fallidos')

/** «Ver N pasos más» (and what the screen reader hears), «, N fallido(s)» when failures hide. */
export function moreLabel(hidden: StackRow[]): { text: string; spoken: string } {
  const failed = hidden.filter((r) => r.kind === 'step' && r.state === 'failed').length
  const text = `Ver ${pasos(hidden.length)} más${failed ? `, ${fallidos(failed)}` : ''}`
  const allDone = hidden.every((r) => r.kind === 'step' && r.state === 'done')
  return { text, spoken: allDone ? `${text}, ${hidden.length === 1 ? 'hecho' : 'todos hechos'}` : text }
}

// ── The line ──────────────────────────────────────────────────────────────

function tally(rows: StackRow[]) {
  const steps = rows.filter((r): r is StepRow => r.kind === 'step')
  const approvals = rows.filter((r): r is ApprovalRow => r.kind === 'approval')
  const count = (...d: ApprovalOutcome[]) => approvals.filter((a) => d.includes(a.decision)).length
  return {
    steps: steps.length,
    failed: steps.filter((s) => s.state === 'failed').length,
    running: steps.filter((s) => s.state === 'running'),
    types: [...new Set(steps.map((s) => stepType(s.name)))],
    approved: count('approved', 'resolved'),
    denied: count('denied'),
    expired: count('expired'),
  }
}

/** The approval pieces of the summary and the announcement, by result. */
function approvalPieces(t: ReturnType<typeof tally>, withPlain: boolean): string[] {
  return [
    withPlain && t.approved ? plural(t.approved, 'permiso', 'permisos') : '',
    t.denied ? plural(t.denied, 'permiso rechazado', 'permisos rechazados') : '',
    t.expired ? plural(t.expired, 'permiso sin respuesta', 'permisos sin respuesta') : '',
  ].filter(Boolean)
}

const listJoin = (xs: string[]) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} y ${xs.at(-1)}`)

export type PieceTone = 'live' | 'detail' | 'count' | 'approvals' | 'failed' | 'types' | 'time'
export interface LineView {
  icon: 'running' | 'done' | 'failed'
  /** Visible, after the icon, joined by «·». */
  pieces: { text: string; tone: PieceTone }[]
  /** The button's accessible text. */
  spoken: string
}

/** The summary line: what runs (or ran last), what it does, the steps and the counter while live; counts, kinds and total once done. */
export function lineView(rows: StackRow[], mode: StackMode, startedAt: number | null, endedAt: number | null, now: number): LineView {
  const t = tally(rows)
  if (mode === 'live') {
    // What runs now, or else the last thing done, with what it does: the line follows the turn.
    const steps = rows.filter((r): r is StepRow => r.kind === 'step')
    const current = t.running[0] ?? steps.at(-1)
    const label = current ? stepPhrase(current.name) + (t.running.length > 1 ? ` y ${t.running.length - 1} más` : '') : 'Pensando'
    const sub = current ? stepSub(current) : null
    const pieces: LineView['pieces'] = [{ text: label, tone: 'live' }]
    if (sub) pieces.push({ text: sub.short, tone: 'detail' })
    if (t.steps > 1) pieces.push({ text: pasos(t.steps), tone: 'count' })
    if (t.failed) pieces.push({ text: fallidos(t.failed), tone: 'failed' })
    const counter = startedAt == null ? '' : liveDuration((now - startedAt) / 1000)
    if (counter) pieces.push({ text: counter, tone: 'time' })
    const said = [label, sub?.short, t.steps > 1 ? pasos(t.steps) : '', t.failed ? fallidos(t.failed) : ''].filter(Boolean).join(', ')
    return { icon: t.failed ? 'failed' : 'running', pieces, spoken: `Pasos de esta respuesta. En curso: ${said}` }
  }
  const pieces: LineView['pieces'] = []
  const spoken: string[] = []
  const add = (text: string, tone: PieceTone, said = text) => {
    pieces.push({ text, tone })
    spoken.push(said)
  }
  // One step alone says what it did («Buscando herramientas»), not «1 paso».
  const only = rows.length === 1 && rows[0]!.kind === 'step' ? rows[0]! : null
  if (only) add(stepPhrase(only.name), 'count')
  else if (t.steps) add(pasos(t.steps), 'count')
  for (const p of approvalPieces(t, true)) add(p, 'approvals')
  if (t.failed) add(fallidos(t.failed), 'failed')
  if (!only && t.types.length && t.types.length <= 3) add(listJoin(t.types), 'types')
  if (mode === 'done' && startedAt != null && endedAt != null) {
    const s = (endedAt - startedAt) / 1000
    if (valid(s)) add(durationText(s), 'time', durationSpoken(s))
  }
  return { icon: t.failed ? 'failed' : 'done', pieces, spoken: `Pasos de esta respuesta: ${spoken.join(', ')}` }
}

// ── A row ─────────────────────────────────────────────────────────────────

export type RowIcon = 'done' | 'failed' | 'running' | 'unfinished' | ApprovalOutcome
export interface RowView {
  state: RowState
  icon: RowIcon
  phrase: string
  /** «Falló», «En curso» or nothing. */
  word: string
  /** `null`: no duration cell at all (history, unfinished, approvals). */
  duration: string | null
  /** The second line: an approval's result, or a server tool's name and what the call did (`title` = full). */
  sub: { text: string; title?: string } | null
  spoken: string
}

const APPROVAL_RESULT: Record<ApprovalOutcome, (by: string | null) => string> = {
  approved: (by) => (by ? `Aprobado por ${by}` : 'Aprobado'),
  denied: (by) => (by ? `Rechazado por ${by}` : 'Rechazado'),
  expired: () => 'Nadie respondió a tiempo',
  resolved: () => 'Ya no está pendiente',
}
const lowerFirst = (s: string) => s.charAt(0).toLowerCase() + s.slice(1)
const SAID: Record<StepState | 'unfinished', string> = { done: 'hecho', failed: 'ha fallado', running: 'en curso', unfinished: 'sin terminar' }

export function rowView(row: StackRow, mode: StackMode, now: number): RowView {
  if (row.kind === 'approval') {
    const phrase = `Permiso para ${lowerFirst(row.title)}`
    const result = APPROVAL_RESULT[row.decision](row.by)
    return { state: 'approval', icon: row.decision, phrase, word: '', duration: null, sub: { text: result }, spoken: `${phrase}: ${lowerFirst(result)}` }
  }
  const state = rowState(row, mode) as StepState | 'unfinished'
  const phrase = stepPhrase(row.name)
  const ext = stepSub(row)
  const finished = state === 'done' || state === 'failed'
  const seconds = row.ms == null ? null : row.ms / 1000
  let duration: string | null = null
  if (mode !== 'history' && finished) duration = durationText(seconds)
  else if (mode === 'live' && state === 'running') duration = liveDuration((now - row.since) / 1000)
  const said = mode !== 'history' && finished ? durationSpoken(seconds) : ''
  return {
    state,
    icon: state,
    phrase,
    // With no mark but the failure's, «Sin terminar» is said in words (docs/ui/status-marks.md).
    word: state === 'failed' ? 'Falló' : state === 'running' ? 'En curso' : state === 'unfinished' ? 'Sin terminar' : '',
    duration,
    sub: ext ? { text: ext.short, title: ext.full } : null,
    spoken: `${phrase}: ${SAID[state]}${said ? `, ${said}` : ''}${ext ? `. ${ext.short}` : ''}`,
  }
}

// ── The one announcement ──────────────────────────────────────────────────

/** What the screen reader hears once, after `turn_end` (`null` for `closed`: the session is leaving). */
export function endAnnouncement(rows: StackRow[], reason: string, seconds: number | null): string | null {
  if (reason === 'closed') return null
  const t = tally(rows)
  const parts: string[] = []
  if (t.steps) {
    const took = durationSpoken(seconds)
    let s = took ? `${pasos(t.steps)} en ${took}` : pasos(t.steps)
    if (t.failed) s += t.failed === 1 ? ', 1 de ellos ha fallado' : `, ${t.failed} de ellos han fallado`
    parts.push(s)
  }
  parts.push(...approvalPieces(t, false))
  const head = reason === 'done' ? 'Fogar ha terminado' : 'Fogar no ha podido terminar'
  return parts.length ? `${head}: ${parts.join(', ')}.` : `${head}.`
}
