import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { listClients } from '@/api/admin'
import type { ClientResponse } from '@/api/types'
import { useEventsStore } from '@/stores/events'

/** Los clientes del gateway (sin claves: solo `key_fp`). Los comparten la barra lateral y Clientes. */
export const useClientsStore = defineStore('clients', () => {
  const items = shallowRef<ClientResponse[]>([])
  const loaded = ref(false)
  const error = ref<string | null>(null)

  async function refresh(): Promise<void> {
    try {
      items.value = await listClients()
      error.value = null
    } catch (e) {
      error.value = e instanceof Error ? e.message : 'No llego al gateway'
    } finally {
      loaded.value = true
    }
  }

  const byId = computed(() => new Map(items.value.map((c) => [c.id, c])))

  // #473: la presencia y los cambios de aparatos llegan por el /events de la pestaña (docs/client-protocol.md §18).
  let siguiendo = false
  function follow(): void {
    const events = useEventsStore()
    events.ensure()
    if (siguiendo) return
    siguiendo = true
    events.subscribe((ev) => {
      const id = typeof ev.device_id === 'string' ? ev.device_id : null
      if (!id) return
      const patch = (fn: (c: ClientResponse) => ClientResponse) => (items.value = items.value.map((c) => (c.id === id ? fn(c) : c)))
      if (ev.type === 'device_connected') patch((c) => ({ ...c, connected: true, connected_since: typeof ev.connected_since === 'string' ? ev.connected_since : null }))
      else if (ev.type === 'device_disconnected') patch((c) => ({ ...c, connected: false, connected_since: null }))
      else if (ev.type === 'device_removed') items.value = items.value.filter((c) => c.id !== id)
      else if ((ev.type === 'device_added' || ev.type === 'device_updated') && ev.device && typeof ev.device === 'object') {
        const device = ev.device as ClientResponse
        items.value = byId.value.has(id) ? items.value.map((c) => (c.id === id ? device : c)) : [...items.value, device]
      } else if (ev.type === 'resync') void refresh()
    })
  }

  return { items, loaded, error, byId, refresh, follow }
})
