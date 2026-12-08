import { describe, expect, it } from 'vitest'
import { ApiError } from '@/api/http'
import { answerErrorText, ApprovalBoard, outcomeText, timeLeft } from './approvals'

// Approvals in the chat (§20): events and the list read on entering can cross; nothing comes back.

const requested = (id: string, extra: object = {}) => ({
  type: 'approval_requested',
  id,
  conversation: 'c1',
  kind: 'exec',
  title: 'Ejecutar un comando',
  summary: 'ls',
  risk: 'high',
  expires_at: '2026-12-07T18:00:00+00:00',
  ...extra,
})
const resolved = (id: string, decision = 'approved', by: string | null = 'Ana') => ({
  type: 'approval_resolved',
  id,
  conversation: 'c1',
  decision,
  by,
})

describe('ApprovalBoard', () => {
  it('a request shows up once and its result closes it for everyone', () => {
    const b = new ApprovalBoard()
    expect(b.apply(requested('a'))).toBe(true)
    expect(b.apply(requested('a'))).toBe(false)
    expect(b.pending.map((a) => a.id)).toEqual(['a'])
    expect(b.announcement).toBe('Fogar pide permiso: Ejecutar un comando.')
    expect(b.apply(resolved('a'))).toBe(true)
    expect(b.pending).toEqual([])
    expect(b.items[0]).toMatchObject({ outcome: 'approved', by: 'Ana' })
    expect(b.announcement).toBe('Fogar pide permiso: Ejecutar un comando.') // results: the chat reads their line
  })

  it('a closed one never comes back from a stale list or a late event', () => {
    const b = new ApprovalBoard()
    b.apply(resolved('a', 'denied'))
    b.load([requested('a')])
    b.apply(requested('a'))
    expect(b.items).toEqual([])
  })

  it('the list adds the pending ones and closes those known before that are missing from it', () => {
    const b = new ApprovalBoard()
    b.apply(requested('a'))
    b.apply(requested('b'))
    const knownBefore = b.pending.map((a) => a.id)
    b.apply(requested('d')) // arrived while the list was on its way: not in it, stays
    b.load([requested('b'), requested('c')], knownBefore)
    expect(b.items.map((a) => [a.id, a.outcome])).toEqual([
      ['a', 'resolved'],
      ['b', null],
      ['d', null],
      ['c', null],
    ])
  })

  it.each([
    ['without id', { id: undefined }],
    ['unknown kind', { kind: 'tool' }],
    ['unknown risk', { risk: 'medium' }],
    ['bad date', { expires_at: 'mañana' }],
    ['title not a string', { title: 1 }],
  ])('a request with an unexpected shape is ignored (%s)', (_, extra) => {
    const b = new ApprovalBoard()
    expect(b.apply(requested('a', extra))).toBe(false)
    b.load([requested('a', extra)])
    expect(b.items).toEqual([])
  })

  it('the same sentence twice is announced twice; a list with several announces them once', () => {
    const b = new ApprovalBoard()
    b.apply(requested('a'))
    const first = b.announced
    b.apply(requested('b'))
    expect(b.announcement).toBe('Fogar pide permiso: Ejecutar un comando.')
    expect(b.announced).toBe(first + 1)
    b.load([requested('c'), requested('d')], ['a', 'b'])
    expect(b.announcement).toBe('Fogar pide permiso para 2 cosas.')
    expect(b.announced).toBe(first + 2)
  })

  it('an unknown decision is ignored', () => {
    const b = new ApprovalBoard()
    b.apply(requested('a'))
    expect(b.apply(resolved('a', 'maybe'))).toBe(false)
    expect(b.pending).toHaveLength(1)
  })
})

describe('texts', () => {
  it.each([
    ['approved', 'Ana', 'Aprobado por Ana.'],
    ['denied', null, 'Rechazado.'],
    ['expired', null, 'Caducó sin respuesta.'],
    ['resolved', null, 'Ya no está pendiente.'],
  ] as const)('%s', (outcome, by, text) => expect(outcomeText({ outcome, by })).toBe(text))

  it('time left as m:ss, null once past', () => {
    expect(timeLeft(125_000, 0)).toBe('2:05')
    expect(timeLeft(500, 0)).toBe('0:01')
    expect(timeLeft(0, 0)).toBeNull()
  })

  it.each([
    [new ApiError('forbidden', 403, 'missing_scope'), 'No puedes contestar esta: la tiene que aprobar un administrador.'],
    [new ApiError('conflict', 409, 'already_resolved'), 'Ya estaba contestada.'],
    [new ApiError('not-configured', 503, 'audit_unavailable'), 'No se pudo apuntar en el registro, así que no se ha contestado. Prueba otra vez.'],
    [new ApiError('not-configured', 503, 'orchestrator_unavailable'), 'OpenClaw no responde: sigue pendiente. Prueba otra vez.'],
    [new ApiError('network', 0, 'x'), 'No llego al gateway.'],
  ])('answer error %#', (e, text) => expect(answerErrorText(e)).toBe(text))
})
