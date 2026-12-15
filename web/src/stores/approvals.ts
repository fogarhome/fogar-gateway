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

  async function load(): Promise<void> {
    const mine = ++loads
    const knownBefore = board.value.pending.map((a) => a.id)
    try {
      const list = await getAllApprovals()
      if (mine !== loads || !off) return
      board.value.load(list, knownBefore)
      prune()
    } catch {
      // Without the list the inbox still fills through /events.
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
    stopWatch = watch(
      () => events.connection,
      (state) => {
        if (state === 'ready' && !loaded) {
          loaded = true
          void load()
        }
      },
      { immediate: true },
    )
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
