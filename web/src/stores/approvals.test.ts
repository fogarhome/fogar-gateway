import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { answerApproval, getAllApprovals } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { GatewayEvent } from '@/lib/events'
import { useApprovalsStore } from './approvals'
import { useEventsStore, type EventListener } from './events'

vi.mock('@/api/admin', () => ({ getAllApprovals: vi.fn(), answerApproval: vi.fn() }))
const list = vi.mocked(getAllApprovals)
const post = vi.mocked(answerApproval)

// The approvals inbox (§20): GET /approvals once /events is open, live events after, and again on `resync`.

const requested = (id: string, conversation = 'c1') => ({
  type: 'approval_requested', id, conversation, kind: 'plugin', title: `Pide ${id}`, summary: '', risk: 'normal',
  expires_at: new Date(Date.now() + 60_000).toISOString(),
})

describe('la bandeja de aprobaciones', () => {
  let emit: (ev: GatewayEvent) => void
  beforeEach(() => {
    setActivePinia(createPinia())
    const events = useEventsStore()
    vi.spyOn(events, 'ensure').mockImplementation(() => {})
    vi.spyOn(events, 'subscribe').mockImplementation((l: EventListener) => {
      emit = (ev) => l(ev, 1)
      return () => true
    })
    list.mockReset()
    post.mockReset()
  })

  it('reads the list only once /events is open, then follows it, and re-reads on resync', async () => {
    list.mockResolvedValue([requested('a', 'c1'), requested('b', 'c2')])
    const store = useApprovalsStore()
    const events = useEventsStore()
    store.start()
    store.start()
    expect(events.subscribe).toHaveBeenCalledTimes(1)
    expect(list).not.toHaveBeenCalled() // nothing between the list and the stream is lost
    events.connection = 'ready'
    await vi.waitFor(() => expect(store.board.items.map((a) => [a.id, a.conversation])).toEqual([['a', 'c1'], ['b', 'c2']]))
    emit(requested('c', 'c3') as GatewayEvent)
    emit({ type: 'approval_resolved', id: 'a', conversation: 'c1', decision: 'approved', by: 'Ana' })
    expect(store.board.items.map((a) => a.id)).toEqual(['b', 'c']) // closed ones leave the inbox
    emit(requested('a') as GatewayEvent) // a late copy does not bring it back
    expect(store.board.items.map((a) => a.id)).toEqual(['b', 'c'])
    list.mockResolvedValue([requested('c', 'c3')])
    emit({ type: 'resync' })
    await vi.waitFor(() => expect(store.board.items.map((a) => a.id)).toEqual(['c'])) // b closed meanwhile
    events.connection = 'reconnecting'
    await nextTick()
    events.connection = 'ready'
    await nextTick()
    expect(list).toHaveBeenCalledTimes(2) // a plain reconnect resumes: no new read
  })

  it('reads the list again when /events comes back after being stopped (a new stream has no replay)', async () => {
    list.mockResolvedValue([requested('a')])
    const store = useApprovalsStore()
    const events = useEventsStore()
    store.start()
    events.connection = 'ready'
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    events.connection = 'stopped' // a 401/403
    await nextTick()
    list.mockResolvedValue([requested('a'), requested('b')])
    events.connection = 'ready' // the panel was opened: `ensure()` made a new stream
    await vi.waitFor(() => expect(store.board.items.map((a) => a.id)).toEqual(['a', 'b']))
    expect(list).toHaveBeenCalledTimes(2)
  })

  it('a read that was on its way when /events stopped does not count for the stream that follows', async () => {
    let finish: (v: unknown[]) => void = () => {}
    list.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
    list.mockResolvedValue([requested('a'), requested('b')])
    const store = useApprovalsStore()
    const events = useEventsStore()
    store.start()
    events.connection = 'ready'
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(1)) // in flight
    events.connection = 'stopped'
    await nextTick()
    events.connection = 'ready' // reopened while the first read is still pending
    await nextTick()
    finish([requested('a')])
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(2)) // read again, not taken as done
    await vi.waitFor(() => expect(store.board.items.map((a) => a.id)).toEqual(['a', 'b']))
  })

  it('answers with the chat rules and stops on sign-out', async () => {
    list.mockResolvedValue([requested('a')])
    post.mockRejectedValue(new ApiError('forbidden', 403, 'missing_scope'))
    const store = useApprovalsStore()
    store.start()
    useEventsStore().connection = 'ready'
    await vi.waitFor(() => expect(store.board.items).toHaveLength(1))
    await store.answer('a', 'approve')
    expect(post).toHaveBeenCalledWith('a', 'approve')
    expect(store.board.items[0]).toMatchObject({ answering: null, error: expect.stringContaining('administrador') })
    post.mockRejectedValue(new ApiError('conflict', 409, 'already_resolved'))
    await store.answer('a', 'deny')
    expect(store.board.items).toEqual([])
    store.stop()
    expect(store.board.items).toEqual([])
  })

  it('reads the list again on the next ready if the first read failed', async () => {
    list.mockRejectedValueOnce(new ApiError('server', 503, 'x')).mockResolvedValue([requested('a')])
    const store = useApprovalsStore()
    const events = useEventsStore()
    store.start()
    events.connection = 'ready'
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    await nextTick()
    events.connection = 'reconnecting'
    await nextTick()
    events.connection = 'ready'
    await vi.waitFor(() => expect(store.board.items).toHaveLength(1))
  })
})
