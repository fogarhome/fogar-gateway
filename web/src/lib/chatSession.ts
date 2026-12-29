import { computed, reactive } from 'vue'
import { ApiError } from '@/api/http'
import type { ConversationLive, OutgoingAttachment } from '@/api/types'
import { ApprovalBoard, type ApprovalDecision } from './approvals'
import { ChatLog, type ServerMessage } from './chat'
import type { GatewayEvent, StreamState } from './events'
import { turnErrorText } from './labels'

// Una conversación en vivo (5.0, docs/client-protocol.md §16): su estado al entrar
// (`GET /conversations/{id}`, con `as_of`) y, desde ahí, lo que llega por el `/events` de la
// pestaña. Escribir es un POST; parar y quitar, también. Sin Vue Router ni store: se prueba solo.

export type Connection =
  | 'connecting' // abriendo /events o leyendo el estado al entrar
  | 'ready'
  | 'reconnecting' // /events se cortó: reconecta solo
  | 'stopped' // el token ya no vale o no tiene permiso (ver `notice`)

export interface ChatDeps {
  /** El `/events` de la pestaña: escuchar y su estado. */
  subscribe: (listener: (event: GatewayEvent, id: number | null) => void) => () => void
  streamState: () => StreamState
  getLive: (id: string) => Promise<ConversationLive>
  postMessage: (id: string, text: string, interrupt: boolean, attachments: OutgoingAttachment[]) => Promise<{ message_id: string }>
  cancelTurn: (id: string, turnId?: string) => Promise<{ cancelled: boolean }>
  withdrawMessage: (id: string, messageId: string) => Promise<void>
  /** Approvals (docs/client-protocol.md §20): the pending ones on entering, and answering one. */
  getApprovals: (id: string) => Promise<unknown[]>
  answerApproval: (approvalId: string, decision: ApprovalDecision) => Promise<unknown>
}

export interface ChatSessionState {
  readonly connection: Connection
  /** El estado al entrar ya está leído: lo siguiente llega por /events. */
  loaded: boolean
  /** Algo que no salió (un envío, parar, quitar), en una frase. */
  notice: string | null
  /** Un envío en marcha (esperando el `202`). */
  sending: boolean
  /** Sube con cada `resync`: hay que volver a leer lo dicho. */
  epoch: number
  log: ChatLog
  approvals: ApprovalBoard
}

/** Lo que el gateway quita a los extremos (str.strip(), más los surrogates sueltos, G-r4-1). */
export function cleanText(text: string): string {
  return text.replace(/\p{Cs}/gu, '').replace(/^[\s\x1c-\x1f\x85]+|[\s\x1c-\x1f\x85]+$/g, '')
}

/** Los rechazos propios de un envío: con archivos, o a un chat que se elimina (§14 y §16). */
function sendErrorText(e: unknown, attachments: OutgoingAttachment[]): string {
  if (e instanceof ApiError) {
    const name = typeof e.detail?.index === 'number' ? attachments[e.detail.index]?.name : undefined
    const file = name ? `«${name}»` : 'uno de los archivos'
    if (e.message === 'conversation_deleting') return 'No se envió: este chat se está eliminando.'
    if (e.message === 'attachment_too_large') return name ? `No se envió: ${file} ocupa demasiado.` : 'No se envió: los archivos ocupan demasiado juntos.'
    if (e.message === 'unsupported_attachment' || e.message === 'invalid_attachment') return `No se envió: Fogar no puede leer ${file}.`
    if (e.status === 413) return 'No se envió: el mensaje ocupa demasiado.'
    if (e.status === 408) return 'No se envió: ha tardado demasiado en subir. Prueba otra vez.'
    if (e.message === 'too_many_transfers' || e.message === 'transfers_busy') return 'No se envió: ya hay otros archivos subiendo. Prueba en unos segundos.'
  }
  return errorText(e, 'enviar el mensaje')
}

function errorText(e: unknown, what: string): string {
  if (e instanceof ApiError) {
    if (e.status === 403) return `No tienes permiso para ${what} aquí.`
    if (e.status === 404) return 'Esta conversación ya no existe.'
    if (e.status === 502) return `${turnErrorText(e.message)}.`
    if (e.status === 503) return 'La conversación está ocupada o OpenClaw no responde: prueba otra vez.'
    if (e.kind === 'network') return 'No llego al gateway.'
  }
  return `No se pudo ${what}.`
}

export function createChatSession(conversationId: string, deps: ChatDeps) {
  let asOf = Number.POSITIVE_INFINITY // hasta leer el estado: nada se aplica
  let held: Array<[GatewayEvent, number | null]> = []
  let unsubscribe: (() => void) | null = null
  let disposed = false
  let loads = 0

  const state = reactive({
    loaded: false,
    notice: null as string | null,
    sending: false,
    epoch: 0,
    log: new ChatLog(conversationId),
    approvals: new ApprovalBoard(),
    connection: computed<Connection>(() => {
      const stream = deps.streamState()
      if (stream === 'stopped') return 'stopped'
      if (stream === 'reconnecting') return 'reconnecting'
      return stream === 'ready' && state.loaded ? 'ready' : 'connecting'
    }),
  }) as ChatSessionState

  function mine(event: GatewayEvent): boolean {
    return event.conversation === conversationId
  }

  function onEvent(event: GatewayEvent, id: number | null): void {
    if (event.type === 'resync') {
      // Lo perdido ya no está en el gateway: se vuelve a leer todo.
      state.log.closeOpenTurns()
      state.epoch += 1
      void load()
      return
    }
    if (!mine(event)) return
    // Approvals are idempotent and do not depend on `as_of`: applied straight away, never held.
    if (event.type.startsWith('approval_')) {
      // Once closed it hangs from the turn that asked for it (or the last line when it arrived).
      const turn = state.log.openTurnId
      const anchor = turn ? `t-${turn}` : (state.log.lines.at(-1)?.key ?? null)
      // Resolved while a turn of this conversation is open: a row of that turn's stack (tool-stack.md §5).
      if (state.approvals.apply(event, anchor) && event.type === 'approval_resolved') {
        const approval = state.approvals.items.find((a) => a.id === event.id)
        if (approval) state.log.addApproval(approval)
      }
      return
    }
    if (!state.loaded) {
      held.push([event, id])
      return
    }
    if (id != null && id <= asOf) return // ya venía en el estado al entrar
    state.log.apply(event as ServerMessage)
  }

  /** Lee el estado al entrar y aplica lo que llegó mientras tanto con id > `as_of`. */
  async function load(): Promise<void> {
    const mineLoad = ++loads
    state.loaded = false
    try {
      // Without the approvals list the chat still works: new ones keep arriving through /events.
      const knownBefore = state.approvals.pending.map((a) => a.id)
      const [live, approvals] = await Promise.all([
        deps.getLive(conversationId),
        deps.getApprovals(conversationId).catch(() => null),
      ])
      if (disposed || mineLoad !== loads) return
      if (approvals) state.approvals.load(approvals, knownBefore)
      asOf = live.as_of
      state.log.clear()
      for (const message of live.pending) state.log.apply(message as ServerMessage)
      if (live.turn) {
        state.log.apply({ ...live.turn, type: 'turn_start' } as ServerMessage)
        if (live.turn.text) state.log.apply({ type: 'token', turn_id: live.turn.turn_id, text: live.turn.text })
        for (const step of live.turn.steps ?? []) state.log.apply(step as ServerMessage)
      }
      state.loaded = true
      const pending = held
      held = []
      for (const [event, id] of pending) onEvent(event, id)
    } catch (e) {
      if (disposed || mineLoad !== loads) return
      state.notice = errorText(e, 'abrir la conversación')
    }
  }

  async function cancel(turnId?: string): Promise<void> {
    try {
      await deps.cancelTurn(conversationId, turnId)
    } catch (e) {
      state.notice = errorText(e, 'parar')
    }
  }

  return {
    state,
    start(): void {
      unsubscribe = deps.subscribe(onEvent)
      void load()
    },
    /** Escribe. `interrupt`: enviar ahora (para el turno en curso y responde a este). */
    async send(text: string, interrupt = false, attachments: OutgoingAttachment[] = []): Promise<boolean> {
      const clean = cleanText(text)
      if ((!clean && !attachments.length) || state.sending || state.connection !== 'ready') return false
      state.sending = true
      state.notice = null
      try {
        await deps.postMessage(conversationId, clean, interrupt, attachments)
        return true // su línea llega por /events (`message`)
      } catch (e) {
        state.notice = sendErrorText(e, attachments)
        return false
      } finally {
        state.sending = false
      }
    },
    cancel: () => cancel(),
    /**
     * «Enviar ahora» en el primero de la cola: para el turno que se está respondiendo, y el mensaje
     * sale detrás. Sin turno abierto no hace nada: el mensaje ya va a salir, y `/cancel` sin turno
     * pararía justo ese (el siguiente pendiente, docs/client-protocol.md §4). `interrupt` no sirve:
     * va en un POST nuevo, así que reenviaría el texto (duplicado) y en ese hueco también para el siguiente.
     * Lleva el `turn_id`: si ese turno acaba justo antes de que llegue, el gateway no para nada.
     */
    async sendNow(): Promise<void> {
      const turnId = state.log.openTurnId
      if (turnId) await cancel(turnId)
    },
    async withdraw(messageId: string): Promise<void> {
      try {
        await deps.withdrawMessage(conversationId, messageId)
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return // ya no estaba pendiente
        state.notice = errorText(e, 'quitar el mensaje')
      }
    },
    /** Answers an approval; its result arrives for everyone as `approval_resolved`. */
    async answer(approvalId: string, decision: ApprovalDecision): Promise<void> {
      await state.approvals.answer(approvalId, decision, deps.answerApproval)
    },
    /** Lo dicho se ha vuelto a leer: fuera lo terminado antes de pedirlo (`keys`). */
    historyReloaded(keys: string[]): void {
      state.log.dropReloaded(keys)
    },
    /** «Reintentar»: vuelve a leer el estado. */
    reconnect(): void {
      state.notice = null
      void load()
    },
    dispose(): void {
      disposed = true
      unsubscribe?.()
      unsubscribe = null
    },
  }
}

export type ChatSession = ReturnType<typeof createChatSession>
