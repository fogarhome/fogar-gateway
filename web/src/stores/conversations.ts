import { defineStore } from 'pinia'
import { computed, reactive, ref, shallowRef } from 'vue'
import { archiveConversation, deleteConversation, listConversations } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { Conversation } from '@/api/types'

/** Las conversaciones de toda la casa (sin texto: el título viene de OpenClaw). Las comparten la lista y cada conversación. */
export const useConversationsStore = defineStore('conversations', () => {
  /** Las de la lista; las archivadas van aparte. */
  const items = shallowRef<Conversation[]>([])
  const archived = shallowRef<Conversation[]>([])
  const loaded = ref(false)
  const error = ref<string | null>(null)
  /** Las que este navegador ha pedido eliminar y aún no sabe cómo acabó. */
  const removing = reactive(new Set<string>())
  /** Los eventos de /events que cambian la lista. */
  const LIST_EVENTS = new Set(['conversation_archived', 'conversation_unarchived', 'conversation_deleted', 'resync'])
  let reads = 0

  async function refresh(): Promise<void> {
    const mine = ++reads // una lectura vieja no devuelve a la lista lo que se acaba de archivar o eliminar
    try {
      const [active, put] = await Promise.all([listConversations(), listConversations(true)])
      if (mine !== reads) return
      items.value = active
      archived.value = put
      error.value = null
    } catch (e) {
      if (mine !== reads) return
      error.value = e instanceof Error ? e.message : 'No llego al gateway'
    } finally {
      if (mine === reads) loaded.value = true
    }
  }

  /** Una recién creada entra en la lista sin esperar a la siguiente lectura. */
  function add(c: Conversation): void {
    items.value = [c, ...items.value.filter((x) => x.id !== c.id)]
  }

  async function setArchived(id: string, value: boolean): Promise<void> {
    await archiveConversation(id, value)
    await refresh()
  }

  /** Lanza el `ApiError` si no se confirma. Ya no estar (404) cuenta como hecho. */
  async function remove(id: string): Promise<void> {
    removing.add(id)
    try {
      await deleteConversation(id).catch((e: unknown) => {
        if (!(e instanceof ApiError && e.status === 404)) throw e
      })
      items.value = items.value.filter((c) => c.id !== id)
      archived.value = archived.value.filter((c) => c.id !== id)
    } finally {
      await refresh()
      removing.delete(id)
    }
  }

  const byId = computed(() => new Map([...archived.value, ...items.value].map((c) => [c.id, c])))

  return { items, archived, loaded, error, byId, removing, LIST_EVENTS, refresh, add, setArchived, remove }
})
