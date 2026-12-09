import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { ClientResponse } from '@/api/types'
import type { GatewayEvent } from '@/lib/events'
import { useClientsStore } from './clients'
import { useEventsStore, type EventListener } from './events'

const device = (id: string, extra: Partial<ClientResponse> = {}) => ({ id, name: id, is_active: true, ...extra }) as ClientResponse

describe('clientes: la presencia llega por /events (#473)', () => {
  let emit: (ev: GatewayEvent) => void
  beforeEach(() => {
    setActivePinia(createPinia())
    const events = useEventsStore()
    vi.spyOn(events, 'ensure').mockImplementation(() => {})
    vi.spyOn(events, 'subscribe').mockImplementation((l: EventListener) => {
      emit = (ev) => l(ev, 1)
      return () => true
    })
  })

  it('conecta, desconecta, añade, cambia y quita aparatos; se suscribe una sola vez', () => {
    const clients = useClientsStore()
    clients.items = [device('a'), device('b')]
    clients.follow()
    clients.follow()
    expect(useEventsStore().subscribe).toHaveBeenCalledTimes(1)
    emit({ type: 'device_connected', device_id: 'a', connected_since: '2026-12-09T07:02:00Z' })
    expect(clients.byId.get('a')).toMatchObject({ connected: true, connected_since: '2026-12-09T07:02:00Z' })
    emit({ type: 'device_disconnected', device_id: 'a' })
    expect(clients.byId.get('a')).toMatchObject({ connected: false, connected_since: null })
    emit({ type: 'device_added', device_id: 'c', device: device('c', { name: 'Cocina' }) })
    emit({ type: 'device_updated', device_id: 'b', device: device('b', { name: 'Salón' }) })
    expect(clients.items.map((c) => c.name)).toEqual(['a', 'Salón', 'Cocina'])
    emit({ type: 'device_removed', device_id: 'a' })
    expect(clients.items.map((c) => c.id)).toEqual(['b', 'c'])
    emit({ type: 'turn_start', conversation: 'x' })
    expect(clients.items).toHaveLength(2)
  })
})
