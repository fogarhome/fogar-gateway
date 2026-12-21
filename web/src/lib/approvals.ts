import { ApiError } from '@/api/http'

// Approvals in the chat (docs/client-protocol.md §20): OpenClaw asks for permission to run a command or
// a plugin action, and anyone who sees the conversation can answer. Only code creates them, never the
// agent. No Vue and no network here: `chatSession.ts` feeds it and it is tested on its own.

export type ApprovalDecision = 'approve' | 'deny'
/** `resolved`: closed elsewhere (OpenClaw's Control UI, or after a reconnect) without a known decision. */
export type ApprovalOutcome = 'approved' | 'denied' | 'expired' | 'resolved'

/** The `approval_requested` event, and each item of `GET /conversations/{id}/approvals`. */
export interface ApprovalRequested {
  type: 'approval_requested'
  id: string
  conversation: string
  kind: 'exec' | 'plugin'
  title: string
  summary: string
  risk: 'normal' | 'high'
  expires_at: string
}

export interface ApprovalResolved {
  type: 'approval_resolved'
  id: string
  conversation: string
  decision: ApprovalOutcome
  by: string | null
}

export interface Approval {
  id: string
  /** The conversation it belongs to («Abrir conversación» in the inbox). */
  conversation: string
  kind: 'exec' | 'plugin'
  title: string
  summary: string
  risk: 'normal' | 'high'
  expiresAt: number
  /** `null` while pending. */
  outcome: ApprovalOutcome | null
  by: string | null
  /** The decision this browser is sending (waiting for the POST). */
  answering: ApprovalDecision | null
  /** Why this browser's answer did not apply, in one sentence (user-facing). */
  error: string | null
  /**
   * The chat line it hangs from once closed (the turn that asked for it, or the last line when it
   * arrived); `null` if it was already pending on entering.
   */
  anchor: string | null
}

function isRequested(value: unknown): value is ApprovalRequested {
  const v = value as Partial<ApprovalRequested> | null
  return (
    !!v &&
    typeof v.id === 'string' &&
    typeof v.conversation === 'string' &&
    (v.kind === 'exec' || v.kind === 'plugin') &&
    typeof v.title === 'string' &&
    typeof v.summary === 'string' &&
    (v.risk === 'normal' || v.risk === 'high') &&
    typeof v.expires_at === 'string' &&
    !Number.isNaN(Date.parse(v.expires_at))
  )
}

const OUTCOMES = new Set<ApprovalOutcome>(['approved', 'denied', 'expired', 'resolved'])

/**
 * The approvals of one conversation, in arrival order. Events and the list read on entering can
 * cross, so everything is idempotent: a closed one never comes back as pending.
 */
export class ApprovalBoard {
  items: Approval[] = []
  /**
   * One sentence for the screen reader on each new request (user-facing). Results are not announced
   * here: their line appears in the chat's polite live region, which reads it once.
   */
  announcement = ''
  /** Bumped on every announcement, so the same sentence twice is still read (the view keys on it). */
  announced = 0
  /** Whether the last announcement includes a high-risk request (the view reads it, not the last item). */
  announcedHigh = false
  private closed = new Set<string>()

  private announce(text: string, high: boolean): void {
    this.announcement = text
    this.announcedHigh = high
    this.announced += 1
  }

  private find(id: string): Approval | undefined {
    return this.items.find((a) => a.id === id)
  }

  private add(r: ApprovalRequested, announce = true, anchor: string | null = null): boolean {
    if (this.find(r.id) || this.closed.has(r.id)) return false
    this.items.push({
      id: r.id,
      conversation: r.conversation,
      kind: r.kind,
      title: r.title,
      summary: r.summary,
      risk: r.risk,
      expiresAt: Date.parse(r.expires_at),
      outcome: null,
      by: null,
      answering: null,
      error: null,
      anchor,
    })
    if (announce) this.announce(`Fogar pide permiso: ${r.title}.`, r.risk === 'high')
    return true
  }

  /** Applies an `approval_*` event (`anchor`: see `Approval.anchor`). Returns `true` if something changed. */
  apply(event: { type: string; [key: string]: unknown }, anchor: string | null = null): boolean {
    if (event.type === 'approval_requested') return isRequested(event) && this.add(event, true, anchor)
    if (event.type !== 'approval_resolved') return false
    const r = event as unknown as ApprovalResolved
    if (typeof r.id !== 'string' || !OUTCOMES.has(r.decision)) return false
    this.closed.add(r.id)
    const item = this.find(r.id)
    if (!item || item.outcome) return false
    item.outcome = r.decision
    item.by = typeof r.by === 'string' ? r.by : null
    item.answering = null
    item.error = null
    return true
  }

  /**
   * The pending ones read on entering (or after a `resync`). `knownBefore`: the ones that were pending
   * when the list was requested; those missing from it were closed meanwhile. One that arrived by event
   * while the list was on its way is not in it and stays. Closed ones stay as they are.
   */
  load(list: unknown[], knownBefore: Iterable<string> = []): void {
    const stale = new Set(knownBefore)
    const pending = new Set<string>()
    const added: string[] = []
    let high = false
    for (const item of list) {
      if (isRequested(item)) {
        pending.add(item.id)
        if (this.add(item, false)) {
          added.push(item.title)
          high ||= item.risk === 'high'
        }
      }
    }
    for (const item of this.items) {
      if (!item.outcome && stale.has(item.id) && !pending.has(item.id)) {
        item.outcome = 'resolved'
        item.answering = null
        this.closed.add(item.id)
      }
    }
    if (added.length === 1) this.announce(`Fogar pide permiso: ${added[0]}.`, high)
    else if (added.length > 1) this.announce(`Fogar pide permiso para ${added.length} cosas.`, high)
  }

  get pending(): Approval[] {
    return this.items.filter((a) => !a.outcome)
  }

  /**
   * Answers one through `send` (`POST /approvals/{id}`). On success it stays `answering` until
   * `approval_resolved` closes it for everyone: no second click. A 404 or 409 closes it here too.
   */
  async answer(id: string, decision: ApprovalDecision, send: (id: string, decision: ApprovalDecision) => Promise<unknown>): Promise<void> {
    const item = this.find(id)
    if (!item || item.outcome || item.answering) return
    item.answering = decision
    item.error = null
    try {
      await send(id, decision)
    } catch (e) {
      item.answering = null
      if (e instanceof ApiError && (e.status === 404 || e.status === 409)) {
        // The gateway says it is no longer pending.
        this.apply({ type: 'approval_resolved', id, decision: 'resolved', by: null })
        return
      }
      item.error = answerErrorText(e)
    }
  }
}

/** How long after its time a card waits for OpenClaw's `approval_resolved` before it counts as expired. */
export const GRACE_MS = 10_000

/** Still waiting for an answer at `now` (closed, or past its time plus the grace, is not). */
export function isOpen(a: Pick<Approval, 'outcome' | 'expiresAt'>, now: number): boolean {
  return !a.outcome && a.expiresAt + GRACE_MS >= now
}

/** How one ended, in one sentence (user-facing, Spanish). */
export function outcomeText(a: Pick<Approval, 'outcome' | 'by'>): string {
  const by = a.by ? ` por ${a.by}` : ''
  switch (a.outcome) {
    case 'approved':
      return `Aprobado${by}.`
    case 'denied':
      return `Rechazado${by}.`
    case 'expired':
      return 'Caducó sin respuesta.'
    case 'resolved':
      // Closed in OpenClaw's Control UI, or gone after a gateway restart (it comes back with a new id).
      return 'Ya no está pendiente.'
    default:
      return ''
  }
}

/** Time left as `m:ss`; `null` once it is past. */
export function timeLeft(expiresAt: number, now: number): string | null {
  const s = Math.ceil((expiresAt - now) / 1000)
  if (s <= 0) return null
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

/** Why an answer was not applied (`POST /approvals/{id}`), in one sentence (user-facing). */
export function answerErrorText(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 403) return 'No puedes contestar esta: la tiene que aprobar un administrador.'
    if (e.status === 404) return 'Esta aprobación ya no existe.'
    if (e.status === 409) return 'Ya estaba contestada.'
    if (e.status === 503 && e.message === 'audit_unavailable')
      return 'No se pudo apuntar en el registro, así que no se ha contestado. Prueba otra vez.'
    if (e.status === 503) return 'OpenClaw no responde: sigue pendiente. Prueba otra vez.'
    if (e.kind === 'network') return 'No llego al gateway.'
  }
  return 'No se pudo contestar.'
}
