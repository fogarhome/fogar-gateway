import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { answerApproval, getAllApprovals } from '@/api/admin'
import { ApprovalBoard, type ApprovalDecision } from '@/lib/approvals'
import { useEventsStore } from '@/stores/events'

/**
 * The approvals inbox (docs/client-protocol.md §20): every pending one this browser can see, in any
 * conversation. Read with `GET /approvals` once the tab's `/events` is open (so nothing falls between
 * the two) and again after a `resync`; the rest arrives live. Same board and rules as the chat's card.
 */
export const useApprovalsStore = defineStore('approvals', () => {
  const board = ref(new ApprovalBoard())
  let off: (() => void) | null = null
  let stopWatch: (() => void) | null = null
  let loads = 0

  /** `false` if the list could not be read (the next time /events is ready tries again). */
  async function load(): Promise<boolean> {
    const mine = ++loads
    const knownBefore = board.value.pending.map((a) => a.id)
    try {
      const list = await getAllApprovals()
      if (mine !== loads || !off) return true
      board.value.load(list, knownBefore)
      prune()
      return true
    } catch {
      return false // new ones still arrive through /events
    }
  }

  // Closed ones leave the inbox (their id stays in the board, so a late event does not bring them back).
  function prune(): void {
    board.value.items = board.value.items.filter((a) => !a.outcome)
  }

  function start(): void {
    if (off) return
    const events = useEventsStore()
    events.ensure()
    off = events.subscribe((event) => {
      if (event.type === 'resync') void load()
      else if (event.type.startsWith('approval_') && board.value.apply(event)) prune()
    })
    let loaded = false
    let loading = false
    let epoch = 0 // bumped on every stop: a read that began before it must not count as the new stream's
    const sync = async (state: string): Promise<void> => {
      if (state === 'stopped') {
        loaded = false // a stream reopened later has no replay: read again
        epoch += 1
      }
      if (state !== 'ready' || loaded || loading) return
      loading = true
      const mine = epoch
      const ok = await load()
      loading = false
      if (mine === epoch) loaded = ok
      else if (events.connection === 'ready') await sync('ready') // it came back while that read ran
    }
    stopWatch = watch(() => events.connection, sync, { immediate: true })
  }

  function stop(): void {
    off?.()
    stopWatch?.()
    off = stopWatch = null
    loads += 1
    board.value = new ApprovalBoard()
  }

  async function answer(id: string, decision: ApprovalDecision): Promise<void> {
    await board.value.answer(id, decision, answerApproval)
    prune()
  }

  return { board, start, stop, answer }
})
