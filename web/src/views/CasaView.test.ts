import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { HaStreamEvent } from '@/api/types'
import { useLiveStore } from '@/stores/live'
import { useSessionStore } from '@/stores/session'

let forbid: () => void = () => {}
let unauth: () => void = () => {}
let emit: (e: HaStreamEvent) => void = () => {}
const stop = vi.fn()
vi.mock('@/api/haStream', () => ({
  followHaStream: vi.fn((o: { onEvent: (e: HaStreamEvent) => void; onForbidden: () => void; onUnauthorized: () => void }) => {
    emit = o.onEvent
    forbid = o.onForbidden
    unauth = o.onUnauthorized
    return stop
  }),
}))
import CasaView from './CasaView.vue'

const status = (s: string, entities = 2): HaStreamEvent =>
  ({ type: 'status', status: s, ha_version: '2026.11.2', synced_at: null, counts: { floors: 1, areas: 1, devices: 1, entities } }) as HaStreamEvent
const snapshot: HaStreamEvent = {
  type: 'snapshot',
  as_of: 'x',
  floors: [{ floor_id: 'f1', name: 'Planta baja', level: 0, icon: null }],
  areas: [{ area_id: 'salon', name: 'Salón', floor_id: 'f1', icon: null }],
  devices: [],
  labels: [],
  entities: [
    { entity_id: 'light.techo', name: 'Luz del techo', domain: 'light', device_class: null, area_id: 'salon', device_id: null, labels: [], state: 'off', last_changed: null, attributes: {}, exposed: true, hidden: false, entity_category: null },
    { entity_id: 'sensor.temp', name: 'Temperatura', domain: 'sensor', device_class: 'temperature', area_id: 'salon', device_id: null, labels: [], state: '21', last_changed: null, attributes: { unit_of_measurement: '°C' }, exposed: false, hidden: false, entity_category: null },
  ],
}

const apps: { unmount: () => void }[] = []
async function mount() {
  const pinia = createPinia()
  const el = document.createElement('div')
  document.body.appendChild(el)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: CasaView }] })
  const app = createApp(CasaView).use(pinia).use(router)
  useSessionStore(pinia).token = 'tok'
  app.mount(el)
  await nextTick()
  apps.push(app)
  return el
}
const tick = async () => {
  for (let i = 0; i < 4; i++) await nextTick()
}

beforeEach(() => {
  apps.splice(0).forEach((a) => a.unmount())
  document.body.innerHTML = ''
  vi.clearAllMocks()
})

describe('CasaView', () => {
  it('pinta plantas, áreas y entidades de un snapshot, con el distintivo Assist', async () => {
    const el = await mount()
    emit(status('ready'))
    emit(snapshot)
    await tick()
    expect(el.querySelector('h2')?.textContent).toContain('Planta baja')
    expect(el.querySelector('h3')?.textContent).toContain('Salón')
    expect(el.textContent).toContain('Luz del techo')
    expect(el.textContent).toContain('Apagado')
    expect(el.textContent).toContain('21 °C')
    expect(el.querySelectorAll('[data-testid="assist"]')).toHaveLength(1)
  })

  it('se actualiza con un state', async () => {
    const el = await mount()
    emit(snapshot)
    await tick()
    emit({ type: 'state', entity_id: 'light.techo', state: 'on' })
    await tick()
    expect(el.textContent).toContain('Encendido')
    emit({ type: 'state', entity_id: 'light.techo', removed: true })
    await tick()
    expect(el.textContent).not.toContain('Luz del techo')
  })

  it('con auth_invalid dice que Home Assistant rechazó al usuario Fogar', async () => {
    const el = await mount()
    emit(status('auth_invalid'))
    await tick()
    expect(el.querySelector('h1')?.textContent).toContain('Home Assistant rechazó al usuario Fogar')
  })

  it('«sin túnel» cuando está desconectado pero el puente está conectado', async () => {
    const el = await mount()
    useLiveStore().state = { home_assistant: { connected: true, device: { id: 'd', name: 'HA' }, since: 'x', ha_version: null, integration_version: null } } as never
    emit(status('disconnected', 0))
    await tick()
    expect(el.querySelector('h1')?.textContent).toContain('túnel')
  })

  it('al borrarse la copia deja de enseñar la casa vieja', async () => {
    const el = await mount()
    emit(status('ready'))
    emit(snapshot)
    await tick()
    expect(el.textContent).toContain('Luz del techo')
    emit(status('disconnected', 0))
    await tick()
    expect(el.textContent).not.toContain('Luz del techo')
    expect(el.querySelector('input')).toBeNull()
    expect(el.querySelector('h1')?.textContent).toContain('Home Assistant sin conectar')
    // Un state tardío no la resucita.
    emit({ type: 'state', entity_id: 'light.techo', state: 'on' })
    await tick()
    expect(el.textContent).not.toContain('Luz del techo')
  })

  it('al sincronizar de nuevo tampoco enseña la casa anterior', async () => {
    const el = await mount()
    emit(status('ready'))
    emit(snapshot)
    await tick()
    emit(status('syncing', 0))
    await tick()
    expect(el.textContent).not.toContain('Luz del techo')
    expect(el.querySelector('h1')?.textContent).toContain('Sincronizando')
  })

  it('lista, dice cuándo se sincronizó', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-30T10:05:00Z'))
    try {
      const el = await mount()
      emit({ ...(status('ready') as object), synced_at: '2026-11-30T10:00:00+00:00' } as HaStreamEvent)
      emit(snapshot)
      await tick()
      expect(el.querySelector('.fg-meta')?.textContent).toContain('sincronizado hace 5 min')
    } finally {
      vi.useRealTimers()
    }
  })

  it('Assist solo con exposed === true (null: no se sabe)', async () => {
    const el = await mount()
    emit(status('ready'))
    const s = snapshot as { entities: object[] }
    emit({ ...snapshot, entities: s.entities.map((e) => ({ ...e, exposed: null })) } as HaStreamEvent)
    await tick()
    expect(el.textContent).toContain('Luz del techo')
    expect(el.querySelectorAll('[data-testid="assist"]')).toHaveLength(0)
  })

  it('el buscador y el selector de dominio filtran', async () => {
    const el = await mount()
    emit(snapshot)
    await tick()
    const buscador = el.querySelector('input[type="search"], input') as HTMLInputElement
    buscador.value = 'techo'
    buscador.dispatchEvent(new Event('input'))
    await tick()
    expect(el.textContent).toContain('Luz del techo')
    expect(el.textContent).not.toContain('Temperatura')
    buscador.value = ''
    buscador.dispatchEvent(new Event('input'))
    const sel = el.querySelector('select') as HTMLSelectElement
    sel.value = 'sensor'
    sel.dispatchEvent(new Event('change'))
    await tick()
    expect(el.textContent).not.toContain('Luz del techo')
    expect(el.textContent).toContain('Temperatura')
  })

  it('un 403 enseña que no hay permiso y no cierra la sesión', async () => {
    const el = await mount()
    const session = useSessionStore()
    forbid()
    await tick()
    expect(el.querySelector('h1')?.textContent).toContain('No tienes permiso para ver la casa')
    expect(session.token).toBe('tok')
  })

  it('un 401 sí cierra la sesión', async () => {
    await mount()
    const session = useSessionStore()
    unauth()
    await tick()
    expect(session.token).toBeFalsy()
  })

  it('para el flujo al salir', async () => {
    await mount()
    const { followHaStream } = await import('@/api/haStream')
    expect(followHaStream).toHaveBeenCalledTimes(1)
    expect(vi.mocked(followHaStream).mock.calls[0]![0].token).toBe('tok')
    apps.splice(0).forEach((a) => a.unmount())
    expect(stop).toHaveBeenCalledTimes(1)
  })
})
