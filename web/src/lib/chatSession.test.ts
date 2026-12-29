import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { ApiError } from '@/api/http'
import type { ConversationLive } from '@/api/types'
import { createChatSession, type ChatDeps } from './chatSession'
import type { GatewayEvent, StreamState } from './events'

// El chat de una conversación por HTTP (5.0): el estado al entrar, `as_of` y lo que llega por /events.

const LIVE = (extra: Partial<ConversationLive> = {}): ConversationLive =>
  ({ id: 'c1', as_of: 10, turn: null, pending: [], ...extra }) as ConversationLive
const message = (id: string, state = 'pending') => ({
  type: 'message', id, conversation: 'c1', text: id, state, from: { source: 'device', device_id: 'yo', name: 'Mac', self: true },
})
const flush = () => new Promise((r) => setTimeout(r, 0))

function harness(live: ConversationLive = LIVE()) {
  let listener: ((e: GatewayEvent, id: number | null) => void) | null = null
  const stream = ref<StreamState>('ready')
  const deps: ChatDeps = {
    subscribe: (fn) => {
      listener = fn
      return () => (listener = null)
    },
    streamState: () => stream.value,
    getLive: vi.fn(async () => live),
    postMessage: vi.fn(async () => ({ message_id: 'run-1' })),
    cancelTurn: vi.fn(async () => ({ cancelled: true })),
    withdrawMessage: vi.fn(async () => undefined),
    getApprovals: vi.fn(async () => [] as unknown[]),
    answerApproval: vi.fn(async () => ({})),
  }
  const chat = createChatSession('c1', deps)
  const emit = (event: object, id: number | null = null) => listener?.(event as GatewayEvent, id)
  return { chat, deps, stream, emit }
}

const approvalRequested = (id: string) => ({
  type: 'approval_requested', id, conversation: 'c1', kind: 'plugin', title: 'Enviar un correo', summary: '',
  risk: 'normal', expires_at: '2026-12-07T18:00:00+00:00',
})

describe('createChatSession: approvals', () => {
  it('reads the pending ones on entering and applies events even while loading, whatever their id', async () => {
    const h = harness()
    h.deps.getApprovals = vi.fn(async () => [approvalRequested('a')])
    h.chat.start()
    h.emit(approvalRequested('b'), 3) // during the load and with id ≤ as_of: still applied
    await flush()
    expect(h.chat.state.approvals.items.map((a) => a.id)).toEqual(['b', 'a'])
    h.emit({ type: 'approval_resolved', id: 'a', conversation: 'c1', decision: 'denied', by: 'Ana' }, 11)
    h.emit(approvalRequested('z'), 12)
    h.emit({ ...approvalRequested('x'), conversation: 'otra' }, 13)
    expect(h.chat.state.approvals.pending.map((a) => a.id)).toEqual(['b', 'z'])
    expect(h.chat.state.log.lines).toHaveLength(0) // not chat lines
  })

  it('without the approvals list the chat still opens', async () => {
    const h = harness()
    h.deps.getApprovals = vi.fn(async () => {
      throw new ApiError('server', 500, 'x')
    })
    h.chat.start()
    await flush()
    expect(h.chat.state.connection).toBe('ready')
    expect(h.chat.state.notice).toBeNull()
  })

  it('answers once; a failed answer is said on its card and it stays pending', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit(approvalRequested('a'), 11)
    let release!: () => void
    h.deps.answerApproval = vi.fn(
      () =>
        new Promise((_, reject) => {
          release = () => reject(new ApiError('forbidden', 403, 'missing_scope'))
        }),
    )
    const first = h.chat.answer('a', 'approve')
    await h.chat.answer('a', 'deny') // the first is still on its way
    expect(h.deps.answerApproval).toHaveBeenCalledTimes(1)
    expect(h.deps.answerApproval).toHaveBeenCalledWith('a', 'approve')
    release()
    await first
    const card = h.chat.state.approvals.items[0]!
    expect(card.error).toBe('No puedes contestar esta: la tiene que aprobar un administrador.')
    expect(card.outcome).toBeNull()
    expect(card.answering).toBeNull()
  })

  it('after a 200 the card stays busy until its approval_resolved: no second answer', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit(approvalRequested('a'), 11)
    await h.chat.answer('a', 'approve')
    await h.chat.answer('a', 'deny')
    expect(h.deps.answerApproval).toHaveBeenCalledTimes(1)
    expect(h.chat.state.approvals.items[0]!.answering).toBe('approve')
    h.emit({ type: 'approval_resolved', id: 'a', conversation: 'c1', decision: 'approved', by: 'Ana' }, 12)
    expect(h.chat.state.approvals.items[0]).toMatchObject({ outcome: 'approved', answering: null })
  })

  it.each([404, 409])('a %s on answering closes the card instead of leaving it answerable', async (status) => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit(approvalRequested('a'), 11)
    h.deps.answerApproval = vi.fn(async () => {
      throw new ApiError(status === 404 ? 'not-found' : 'conflict', status, 'x')
    })
    await h.chat.answer('a', 'approve')
    expect(h.chat.state.approvals.items[0]).toMatchObject({ outcome: 'resolved', error: null })
  })

  it('a resync reads the list again and closes the pending ones missing from it', async () => {
    const h = harness()
    h.deps.getApprovals = vi.fn(async () => [approvalRequested('a')])
    h.chat.start()
    await flush()
    h.deps.getApprovals = vi.fn(async () => [approvalRequested('b')])
    h.emit({ type: 'resync' })
    await flush()
    expect(h.chat.state.approvals.items.map((x) => [x.id, x.outcome])).toEqual([
      ['a', 'resolved'],
      ['b', null],
    ])
  })
})

describe('createChatSession', () => {
  it('entra con el estado leído (turno en curso y pendientes) y descarta lo que ya traía (id ≤ as_of)', async () => {
    const h = harness(LIVE({ turn: { turn_id: 'T', origin: 'user', text: 'lleva' }, pending: [message('m2')] }))
    h.chat.start()
    h.emit({ type: 'token', turn_id: 'T', conversation: 'c1', text: 'antes' }, 9) // mientras carga
    await flush()
    expect(h.chat.state.connection).toBe('ready')
    h.emit({ type: 'token', turn_id: 'T', conversation: 'c1', text: ' más' }, 11)
    h.emit({ type: 'token', turn_id: 'T', conversation: 'otra', text: 'ajeno' }, 12)
    const lines = h.chat.state.log.lines
    expect(lines.map((l) => l.text)).toEqual(['m2', 'lleva más'])
  })

  it('al entrar a mitad de turno aplica los pasos que ya lleva', async () => {
    const step = (n: number, state: string) => ({ type: 'turn_step', turn_id: 'T', step: n, name: 'web_search', state, ms: null })
    const h = harness(LIVE({ turn: { turn_id: 'T', origin: 'user', text: '', steps: [step(1, 'done'), step(2, 'running')] } }))
    h.chat.start()
    await flush()
    const rows = h.chat.state.log.lines[0]?.steps ?? []
    expect(rows.map((r) => ('state' in r ? r.state : r.kind))).toEqual(['done', 'running'])
  })

  it('escribe con un POST; la línea llega por su `message`', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    expect(await h.chat.send('  hola  ')).toBe(true)
    expect(h.deps.postMessage).toHaveBeenCalledWith('c1', 'hola', false, [])
    expect(h.chat.state.log.lines).toHaveLength(0)
    h.emit(message('run-1'), 11)
    expect(h.chat.state.log.pending.map((l) => l.messageId)).toEqual(['run-1'])
    expect(await h.chat.send('   ')).toBe(false)
  })

  it('no escribe hasta que /events esté listo, y un fallo del POST se dice', async () => {
    const h = harness()
    h.stream.value = 'reconnecting'
    h.chat.start()
    await flush()
    expect(h.chat.state.connection).toBe('reconnecting')
    expect(await h.chat.send('hola')).toBe(false)
    h.stream.value = 'ready'
    h.deps.postMessage = vi.fn(async () => {
      throw new ApiError('server', 502, 'orchestrator_error')
    })
    const chat = createChatSession('c1', h.deps)
    chat.start()
    await flush()
    expect(await chat.send('hola')).toBe(false)
    expect(chat.state.notice).toBe('OpenClaw rechazó la pregunta.')
  })

  it('parar y quitar van por la API; quitar uno que ya no espera no es un error', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    await h.chat.cancel()
    expect(h.deps.cancelTurn).toHaveBeenCalledWith('c1', undefined) // «Parar»: sin turn_id, lo que haya
    h.deps.withdrawMessage = vi.fn(async () => {
      throw new ApiError('not-found', 404, 'not_pending')
    })
    const chat = createChatSession('c1', h.deps)
    chat.start()
    await flush()
    await chat.withdraw('m1')
    expect(chat.state.notice).toBeNull()
  })

  it('los códigos de error salen en una frase, también los desconocidos', async () => {
    const h = harness()
    h.deps.postMessage = vi.fn(async () => {
      throw new ApiError('server', 502, 'orchestrator_rate_limited')
    })
    h.chat.start()
    await flush()
    await h.chat.send('hola')
    expect(h.chat.state.notice).toBe('El modelo está saturado o sin cuota: prueba más tarde.')
    h.deps.postMessage = vi.fn(async () => {
      throw new ApiError('server', 502, 'codigo_nuevo')
    })
    const chat = createChatSession('c1', h.deps)
    chat.start()
    await flush()
    await chat.send('hola')
    expect(chat.state.notice).toBe('OpenClaw rechazó la pregunta.')
  })

  it('«Enviar ahora» solo para si hay un turno abierto: sin él pararía el propio mensaje', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit(message('m2'), 11)
    await h.chat.sendNow()
    expect(h.deps.cancelTurn).not.toHaveBeenCalled()
    h.emit({ type: 'turn_start', turn_id: 'T', conversation: 'c1', origin: 'user' }, 12)
    await h.chat.sendNow()
    // con el turno que ve: si acaba antes de que llegue el POST, el gateway no para el mensaje
    expect(h.deps.cancelTurn).toHaveBeenCalledWith('c1', 'T')
  })

  it('«Enviar ahora» con solo un aviso de otra conversación abierto no para nada', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit(message('m2'), 11)
    h.emit({ type: 'turn_start', turn_id: 'P', conversation: 'otra', origin: 'push' }, 12)
    await h.chat.sendNow()
    expect(h.deps.cancelTurn).not.toHaveBeenCalled()
  })

  it('un push sin conversación (`conversation: null`, §5) no se pinta en la abierta (#364)', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit({ type: 'turn_start', turn_id: 'A', conversation: null, origin: 'push' }, 11)
    expect(h.chat.state.log.lines).toEqual([])
  })

  it('un resync cierra lo abierto, vuelve a leer el estado y pide releer lo dicho', async () => {
    const h = harness()
    h.chat.start()
    await flush()
    h.emit({ type: 'turn_start', turn_id: 'T', conversation: 'c1', origin: 'user' }, 11)
    h.emit({ type: 'resync' }, 50)
    expect(h.chat.state.epoch).toBe(1)
    await flush()
    expect(h.deps.getLive).toHaveBeenCalledTimes(2)
    expect(h.chat.state.log.lines).toHaveLength(0)
  })

  it('con el token retirado, se para', async () => {
    const h = harness()
    h.stream.value = 'stopped'
    h.chat.start()
    await flush()
    expect(h.chat.state.connection).toBe('stopped')
  })
})

describe('enviar con archivos', () => {
  const pdf = { name: 'a.pdf', mime: 'application/pdf', data: 'eA==' }
  it.each([
    [413, 'attachment_too_large', { index: 0 }, 'No se envió: «a.pdf» ocupa demasiado.'],
    [413, 'attachment_too_large', {}, 'No se envió: los archivos ocupan demasiado juntos.'],
    [422, 'invalid_attachment', { index: 0 }, 'No se envió: Fogar no puede leer «a.pdf».'],
    [413, 'request body too large', undefined, 'No se envió: el mensaje ocupa demasiado.'],
    [429, 'too_many_transfers', {}, 'No se envió: ya hay otros archivos subiendo. Prueba en unos segundos.'],
    [409, 'conversation_deleting', undefined, 'No se envió: este chat se está eliminando.'],
  ])('%i %s se explica', async (status, code, detail, texto) => {
    const { chat, deps } = harness()
    chat.start()
    await flush()
    vi.mocked(deps.postMessage).mockRejectedValue(new ApiError('invalid', status, code, detail))
    expect(await chat.send('', false, [pdf])).toBe(false)
    expect(chat.state.notice).toBe(texto)
  })
})
