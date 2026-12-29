import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ApiError } from '@/api/http'
import type { HaActionRow, HaControl, HaEntity, HaPolicy, HaStreamEvent } from '@/api/types'
import { clearToasts, toasts } from '@/lib/toasts'
import { useLiveStore } from '@/stores/live'
import { type Permission, useSessionStore } from '@/stores/session'

let forbid: () => void = () => {}
let unauth: () => void = () => {}
let emit: (e: HaStreamEvent) => void = () => {}
let open: () => void = () => {}
const stop = vi.fn()
vi.mock('@/api/haStream', () => ({
  followHaStream: vi.fn((o: { onEvent: (e: HaStreamEvent) => void; onOpen: () => void; onForbidden: () => void; onUnauthorized: () => void }) => {
    emit = o.onEvent
    open = o.onOpen
    forbid = o.onForbidden
    unauth = o.onUnauthorized
    return stop
  }),
}))
vi.mock('@/api/haControl', async (original) => ({
  ...(await original<typeof import('@/api/haControl')>()),
  postAction: vi.fn(),
  getControls: vi.fn(),
  getPolicies: vi.fn(),
  putPolicy: vi.fn(),
  deletePolicy: vi.fn(),
  getActions: vi.fn(),
}))
const ha = await import('@/api/haControl')
const postAction = vi.mocked(ha.postAction)
const getControls = vi.mocked(ha.getControls)
const getPolicies = vi.mocked(ha.getPolicies)
const putPolicy = vi.mocked(ha.putPolicy)
const deletePolicy = vi.mocked(ha.deletePolicy)
const getActions = vi.mocked(ha.getActions)
const conAjustes = (policies: HaPolicy[], classifiable: string[] = [], unclassified: string[] = []) => ({ policies, classifiable, unclassified })
vi.mock('@/api/admin', () => ({ listClients: vi.fn(async () => []), sayThrough: vi.fn() }))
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
// Lo que se enseña lo manda el gateway (los permisos de /auth/me): por defecto, los que tendría con ese rol.
const CASA: Permission[] = ['house.view', 'house.control', 'chat']
const TODO: Permission[] = [...CASA, 'house.open', 'settings', 'audit']
async function mount(role?: 'owner' | 'admin' | 'member', permisos?: Permission[]) {
  const pinia = createPinia()
  const el = document.createElement('div')
  document.body.appendChild(el)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: CasaView }] })
  const app = createApp(CasaView).use(pinia).use(router)
  useSessionStore(pinia).token = 'tok'
  if (role) useSessionStore(pinia).user = { id: 'yo', username: 'yo', display_name: 'Yo', role }
  useSessionStore(pinia).permissions = permisos ?? (role === 'member' || !role ? CASA : TODO)
  app.mount(el)
  await nextTick()
  apps.push(app)
  return el
}
const tick = async () => {
  for (let i = 0; i < 10; i++) await nextTick()
}

beforeEach(() => {
  apps.splice(0).forEach((a) => a.unmount())
  document.body.innerHTML = ''
  vi.clearAllMocks()
  clearToasts()
  getControls.mockResolvedValue({})
  getPolicies.mockResolvedValue(conAjustes([]))
  getActions.mockResolvedValue([])
  postAction.mockResolvedValue({ ok: true })
  putPolicy.mockResolvedValue({ ok: true })
  deletePolicy.mockResolvedValue({ ok: true })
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

  it('«Decir algo por un altavoz» sale solo a quien tiene el permiso (#617)', async () => {
    expect((await mount('member')).querySelector('[data-testid="decir"]')).toBeNull()
    expect((await mount('member', [...CASA, 'house.announce'])).querySelector('[data-testid="decir"]')).not.toBeNull()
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

// Control de la casa (#464).
const entidad = (entity_id: string, name: string, extra: Partial<HaEntity> = {}): HaEntity => ({
  entity_id,
  name,
  domain: entity_id.split('.')[0]!,
  device_class: null,
  area_id: 'salon',
  device_id: null,
  labels: [],
  state: 'off',
  last_changed: null,
  attributes: {},
  exposed: true,
  hidden: false,
  entity_category: null,
  ...extra,
})
const casa = (...entities: HaEntity[]): HaStreamEvent => ({ ...snapshot, entities }) as HaStreamEvent
const ctl = (action: string, decision: HaControl['decision'] = 'allow', reason: string | null = null): HaControl => ({
  action,
  level: decision === 'confirm' || reason === 'delicate_requires_admin' ? 'delicate' : 'everyday',
  decision,
  reason,
})
const LUZ = entidad('light.salon', 'Luz del salón')
const CERRADURA = entidad('lock.entrada', 'Cerradura de la entrada', { state: 'locked' })
const ON_OFF = [ctl('turn_on'), ctl('turn_off'), ctl('toggle')]
const fila = (el: HTMLElement, id: string) => el.querySelector(`[data-entidad="${id}"]`) as HTMLElement
const boton = (raiz: Element, texto: string) =>
  [...raiz.querySelectorAll('button')].find((b) => b.textContent?.trim() === texto) as HTMLButtonElement
const fallo = (status: number, code: string, extra: Record<string, unknown> = {}) =>
  new ApiError('server', status, code, { code, ...extra })
async function lista(el: HTMLElement, ...entities: HaEntity[]) {
  emit(status('ready'))
  emit(casa(...entities))
  await tick()
  return el
}

describe('CasaView: controles (#464)', () => {
  it('pide los controles al montar, con la primera foto y solo cuando algo que los decide cambia', async () => {
    const el = await mount('owner')
    expect(getControls).toHaveBeenCalledTimes(1)
    expect(getPolicies).toHaveBeenCalledTimes(1)
    open()
    await lista(el, LUZ)
    expect(getControls).toHaveBeenCalledTimes(2)
    expect(getPolicies).toHaveBeenCalledTimes(2)
    emit({ type: 'state', entity_id: 'light.salon', state: 'on' })
    await tick()
    emit(casa(LUZ)) // la misma casa otra vez (una lista de HA que no toca a los controles)
    await tick()
    expect(getControls).toHaveBeenCalledTimes(2)
    emit(casa({ ...LUZ, exposed: !LUZ.exposed })) // otra exposición a Assist
    await tick()
    expect(getControls).toHaveBeenCalledTimes(3)
    emit({ type: 'state', entity_id: 'light.salon', state: 'off', attributes: { ...LUZ.attributes, supported_features: 99 } })
    await tick()
    expect(getControls).toHaveBeenCalledTimes(4) // ahora sabe hacer otras cosas
    emit({ type: 'controls' }) // otro admin cambió un ajuste
    await tick()
    expect(getControls).toHaveBeenCalledTimes(5)
    expect(getPolicies).toHaveBeenCalledTimes(5)
    open() // reconecta y reanuda: sin foto, nada que pedir
    emit(status('ready'))
    emit({ type: 'state', entity_id: 'light.salon', state: 'on' })
    await tick()
    expect(getControls).toHaveBeenCalledTimes(5)
    open() // reconecta y no puede reanudar (p. ej. le cambiaron los permisos): la foto entera
    emit(status('ready'))
    emit(casa({ ...LUZ, exposed: !LUZ.exposed, state: 'on', attributes: { ...LUZ.attributes, supported_features: 99 } })) // igual que la que tenía
    await tick()
    expect(getControls).toHaveBeenCalledTimes(6)
  })

  it('pinta un interruptor para una luz con allow, y al pulsarlo la enciende', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount(), LUZ, entidad('sensor.temp', 'Temperatura', { state: '21' }))
    const interruptor = fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement
    expect(interruptor.getAttribute('aria-checked')).toBe('false')
    expect(fila(el, 'sensor.temp').querySelector('button, input, select')).toBeNull()
    interruptor.click()
    await tick()
    expect(postAction).toHaveBeenCalledWith('light.salon', { action: 'turn_on' })
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    // El estado nuevo llega por el SSE; encendida, el interruptor la apaga.
    emit({ type: 'state', entity_id: 'light.salon', state: 'on' })
    await tick()
    const encendido = fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement
    expect(encendido.getAttribute('aria-checked')).toBe('true')
    encendido.click()
    await tick()
    expect(postAction).toHaveBeenLastCalledWith('light.salon', { action: 'turn_off' })
  })

  it('el control queda ocupado mientras la orden está en vuelo', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF, 'switch.riego': ON_OFF })
    let acabar!: (v: { ok: true }) => void
    postAction.mockReturnValue(new Promise((r) => (acabar = r)))
    const el = await lista(await mount(), LUZ, entidad('switch.riego', 'Riego'))
    const interruptor = () => fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement
    interruptor().click()
    await tick()
    expect(interruptor().disabled).toBe(true)
    expect((fila(el, 'switch.riego').querySelector('[role="switch"]') as HTMLButtonElement).disabled).toBe(false)
    interruptor().click()
    expect(postAction).toHaveBeenCalledTimes(1)
    acabar({ ok: true })
    await tick()
    expect(interruptor().disabled).toBe(false)
  })

  it('«Abrir» de una cerradura con confirm abre el diálogo y, al aceptar, manda confirm: true', async () => {
    getControls.mockResolvedValue({ 'lock.entrada': [ctl('lock'), ctl('unlock', 'confirm')] })
    const el = await lista(await mount('owner'), CERRADURA)
    boton(fila(el, 'lock.entrada'), 'Abrir').click()
    await tick()
    const dialogo = el.querySelector('[role="alertdialog"]') as HTMLElement
    expect(dialogo.textContent).toContain('¿Abrir Cerradura de la entrada?')
    expect(postAction).not.toHaveBeenCalled()
    ;(dialogo.querySelector('[data-testid="aceptar"]') as HTMLButtonElement).click()
    await tick()
    expect(postAction).toHaveBeenCalledWith('lock.entrada', { action: 'unlock', confirm: true })
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
  })

  it('cancelar el diálogo no manda nada; «Cerrar» (allow) va sin preguntar', async () => {
    getControls.mockResolvedValue({ 'lock.entrada': [ctl('lock'), ctl('unlock', 'confirm')] })
    const el = await lista(await mount('owner'), CERRADURA)
    boton(fila(el, 'lock.entrada'), 'Abrir').click()
    await tick()
    boton(el.querySelector('[role="alertdialog"]')!, 'Cancelar').click()
    await tick()
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(postAction).not.toHaveBeenCalled()
    boton(fila(el, 'lock.entrada'), 'Cerrar').click()
    await tick()
    expect(postAction).toHaveBeenCalledWith('lock.entrada', { action: 'lock' })
  })

  it('en el diálogo el Tab no sale: da la vuelta entre Cancelar y Confirmar', async () => {
    getControls.mockResolvedValue({ 'lock.entrada': [ctl('lock'), ctl('unlock', 'confirm')] })
    const el = await lista(await mount('owner'), CERRADURA)
    boton(fila(el, 'lock.entrada'), 'Abrir').click()
    await tick()
    const dialogo = el.querySelector('[role="alertdialog"]')!
    const cancelar = boton(dialogo, 'Cancelar')!
    const confirmar = boton(dialogo, 'Confirmar')!
    const tab = (shiftKey = false) => {
      const ev = new KeyboardEvent('keydown', { key: 'Tab', shiftKey, bubbles: true, cancelable: true })
      document.dispatchEvent(ev)
      return ev.defaultPrevented
    }
    expect(document.activeElement).toBe(cancelar)
    expect(tab()).toBe(false) // del primero al último lo hace el navegador
    confirmar.focus()
    expect(tab()).toBe(true)
    expect(document.activeElement).toBe(cancelar)
    expect(tab(true)).toBe(true)
    expect(document.activeElement).toBe(confirmar)
    ;(document.activeElement as HTMLElement).blur() // el foco se escapó fuera: vuelve dentro
    expect(tab()).toBe(true)
    expect(document.activeElement).toBe(cancelar)
  })

  it('un 409 inesperado (los controles iban atrasados) pregunta y repite con confirm', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    postAction.mockRejectedValueOnce(fallo(409, 'confirmation_required'))
    const el = await lista(await mount(), LUZ)
    ;(fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement).click()
    await tick()
    const dialogo = el.querySelector('[role="alertdialog"]') as HTMLElement
    expect(dialogo.textContent).toContain('¿Encender Luz del salón?')
    ;(dialogo.querySelector('[data-testid="aceptar"]') as HTMLButtonElement).click()
    await tick()
    expect(postAction).toHaveBeenLastCalledWith('light.salon', { action: 'turn_on', confirm: true })
  })

  it('una entidad solo con deny no tiene botones y enseña el motivo', async () => {
    getControls.mockResolvedValue({
      'lock.entrada': [ctl('unlock', 'deny', 'delicate_requires_admin')],
      'light.salon': [ctl('turn_on', 'deny', 'not_exposed'), ctl('turn_off', 'deny', 'not_exposed')],
      'switch.riego': [ctl('turn_on', 'deny', 'entity_blocked')],
      'fan.techo': [ctl('turn_on', 'deny', 'missing_scope'), ctl('turn_off', 'deny', 'missing_scope')],
    })
    const el = await lista(await mount(), CERRADURA, LUZ, entidad('switch.riego', 'Riego'), entidad('fan.techo', 'Ventilador'))
    expect(fila(el, 'lock.entrada').textContent).toContain('Solo admins')
    expect(fila(el, 'light.salon').textContent).toContain('No expuesta a Assist')
    expect(fila(el, 'switch.riego').textContent).toContain('Bloqueada')
    // Sin `home:control`: la casa se ve, en solo lectura.
    expect(fila(el, 'fan.techo').textContent).toContain('Sin permiso')
    expect(el.querySelectorAll('.entidades button, .entidades input, .entidades select')).toHaveLength(0)
  })

  it('con acciones permitidas y denegadas, solo pinta las permitidas', async () => {
    getControls.mockResolvedValue({ 'lock.entrada': [ctl('lock'), ctl('unlock', 'deny', 'delicate_requires_admin')] })
    const el = await lista(await mount(), CERRADURA)
    expect([...fila(el, 'lock.entrada').querySelectorAll('button')].map((b) => b.textContent?.trim())).toEqual(['Cerrar'])
    expect(fila(el, 'lock.entrada').textContent).not.toContain('Solo admins')
  })

  it('un deslizador de brillo manda turn_on con brightness_pct', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const luz = entidad('light.salon', 'Luz del salón', { state: 'on', attributes: { supported_color_modes: ['brightness'], brightness: 128 } })
    const el = await lista(await mount(), luz)
    const rango = fila(el, 'light.salon').querySelector('input[type="range"]') as HTMLInputElement
    expect(rango.value).toBe('50')
    rango.value = '80'
    rango.dispatchEvent(new Event('change'))
    await tick()
    expect(postAction).toHaveBeenCalledWith('light.salon', { action: 'turn_on', params: { brightness_pct: 80 } })
  })

  it('cancelar la confirmación devuelve el deslizador a la posición real', async () => {
    getControls.mockResolvedValue({ 'valve.riego': [ctl('set_valve_position', 'confirm')] })
    const valvula = entidad('valve.riego', 'Válvula del riego', { state: 'open', attributes: { current_position: 30 } })
    const el = await lista(await mount('owner'), valvula)
    const rango = () => fila(el, 'valve.riego').querySelector('input[type="range"]') as HTMLInputElement
    expect(rango().value).toBe('30')
    rango().value = '90'
    rango().dispatchEvent(new Event('change'))
    await tick()
    boton(el.querySelector('[role="alertdialog"]')!, 'Cancelar').click()
    await tick()
    expect(postAction).not.toHaveBeenCalled()
    expect(rango().value).toBe('30')
  })

  it.each([403, 409, 422, 502, 503])('si la orden falla (%i), el deslizador vuelve a la posición real', async (codigo) => {
    getControls.mockResolvedValue({ 'cover.garaje': [ctl('set_cover_position')] })
    postAction.mockRejectedValue(fallo(codigo, 'ha_action_failed'))
    const garaje = entidad('cover.garaje', 'Garaje', { state: 'open', attributes: { current_position: 100 } })
    const el = await lista(await mount(), garaje)
    const rango = () => fila(el, 'cover.garaje').querySelector('input[type="range"]') as HTMLInputElement
    rango().value = '10'
    rango().dispatchEvent(new Event('change'))
    await tick()
    expect(postAction).toHaveBeenCalledWith('cover.garaje', { action: 'set_cover_position', params: { position: 10 } })
    // Cancela el diálogo de un 409 inesperado, si lo hay.
    const dialogo = el.querySelector('[role="alertdialog"]')
    if (dialogo) boton(dialogo, 'Cancelar').click()
    await tick()
    expect(rango().value).toBe('100')
  })

  it('con la orden hecha, el deslizador enseña la posición que llega por el SSE', async () => {
    getControls.mockResolvedValue({ 'cover.garaje': [ctl('set_cover_position')] })
    const garaje = entidad('cover.garaje', 'Garaje', { state: 'open', attributes: { current_position: 100 } })
    const el = await lista(await mount(), garaje)
    const rango = () => fila(el, 'cover.garaje').querySelector('input[type="range"]') as HTMLInputElement
    rango().value = '10'
    rango().dispatchEvent(new Event('change'))
    await tick()
    emit({ type: 'state', entity_id: 'cover.garaje', state: 'open', attributes: { current_position: 10 } })
    await tick()
    expect(rango().value).toBe('10')
  })

  it('el clima sube y baja en pasos de target_temp_step y cambia de modo', async () => {
    getControls.mockResolvedValue({ 'climate.salon': [ctl('set_temperature'), ctl('set_hvac_mode')] })
    const clima = entidad('climate.salon', 'Termostato', { state: 'heat', attributes: { temperature: 21, hvac_modes: ['off', 'heat'], min_temp: 7, max_temp: 21.5 } })
    const el = await lista(await mount(), clima)
    boton(fila(el, 'climate.salon'), '+').click()
    await tick()
    expect(postAction).toHaveBeenLastCalledWith('climate.salon', { action: 'set_temperature', params: { temperature: 21.5 } })
    boton(fila(el, 'climate.salon'), '−').click()
    await tick()
    expect(postAction).toHaveBeenLastCalledWith('climate.salon', { action: 'set_temperature', params: { temperature: 20.5 } })
    const modo = fila(el, 'climate.salon').querySelector('select') as HTMLSelectElement
    expect(modo.value).toBe('heat')
    modo.value = 'off'
    modo.dispatchEvent(new Event('change'))
    await tick()
    expect(postAction).toHaveBeenLastCalledWith('climate.salon', { action: 'set_hvac_mode', params: { hvac_mode: 'off' } })
  })

  it('una escena es un botón', async () => {
    getControls.mockResolvedValue({ 'scene.cine': [ctl('turn_on')] })
    const el = await lista(await mount(), entidad('scene.cine', 'Cine', { state: null }))
    boton(fila(el, 'scene.cine'), 'Activar').click()
    await tick()
    expect(postAction).toHaveBeenCalledWith('scene.cine', { action: 'turn_on' })
  })

  it('un 503 enseña su mensaje fijo', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    postAction.mockRejectedValue(fallo(503, 'ha_unavailable', { status: 'syncing' }))
    const el = await lista(await mount(), LUZ)
    ;(fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement).click()
    await tick()
    expect(toasts.map((t) => [t.tone, t.title])).toEqual([['bad', 'Home Assistant no está disponible ahora.']])
  })

  it('un 403 de la política dice el motivo y vuelve a pedir los controles', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    postAction.mockRejectedValue(fallo(403, 'action_not_allowed', { reason: 'not_exposed' }))
    const el = await lista(await mount(), LUZ)
    const antes = getControls.mock.calls.length
    ;(fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement).click()
    await tick()
    expect(toasts[0]).toMatchObject({ tone: 'bad', title: 'No tienes permiso para esa acción.', body: 'No expuesta a Assist' })
    expect(getControls.mock.calls.length).toBe(antes + 1)
  })

  it('lo no expuesto a Assist que el gateway deja (a un admin) se ofrece, avisando de que HA puede rechazarlo', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount(), entidad('light.salon', 'Luz del salón', { exposed: false }), entidad('light.techo', 'Techo', { exposed: null }))
    expect(fila(el, 'light.salon').querySelector('[role="switch"]')).not.toBeNull()
    expect(fila(el, 'light.salon').querySelector('[data-testid="sin-assist"]')?.textContent).toContain('Home Assistant puede rechazar sus órdenes')
    expect(fila(el, 'light.techo').querySelector('[data-testid="sin-assist"]')).toBeNull()
  })

  it('si Home Assistant la rechaza por no estar expuesta (ha_code not_allowed), lo dice claro', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    postAction.mockRejectedValue(fallo(502, 'ha_action_failed', { ha_code: 'not_allowed' }))
    const el = await lista(await mount(), entidad('light.salon', 'Luz del salón', { exposed: null }))
    ;(fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement).click()
    await tick()
    expect(toasts[0]!.title).toContain('Comprueba que está expuesta a Assist')
  })

  it('un 403 missing_scope avisa sin cerrar la sesión; un 401 la cierra', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    postAction.mockRejectedValueOnce(new ApiError('forbidden', 403, 'missing_scope'))
    const el = await lista(await mount(), LUZ)
    const session = useSessionStore()
    const pulsar = async () => {
      ;(fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement).click()
      await tick()
    }
    await pulsar()
    expect(toasts[0]!.title).toBe('No tienes permiso para controlar la casa.')
    expect(session.token).toBe('tok')
    postAction.mockRejectedValueOnce(new ApiError('unauthorized', 401, 'not_authenticated'))
    await pulsar()
    expect(session.token).toBeFalsy()
  })

  it('un 401 al pedir los controles cierra la sesión; un 503 solo deja la casa en lectura', async () => {
    getControls.mockRejectedValueOnce(fallo(503, 'ha_unavailable'))
    const el = await mount()
    await tick()
    const session = useSessionStore()
    expect(session.token).toBe('tok')
    expect(toasts).toHaveLength(0)
    getControls.mockRejectedValueOnce(new ApiError('unauthorized', 401, 'not_authenticated'))
    await lista(el, LUZ)
    expect(session.token).toBeFalsy()
  })

  it('unos controles que llegan tarde no pisan a los nuevos', async () => {
    let viejos!: (v: Record<string, HaControl[]>) => void
    getControls.mockReturnValueOnce(new Promise((r) => (viejos = r))).mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount(), LUZ)
    viejos({})
    await tick()
    expect(fila(el, 'light.salon').querySelector('[role="switch"]')).not.toBeNull()
  })

  it('el estado disabled dice «Cortado desde Home Assistant» y no deja controles', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount(), LUZ)
    emit(status('disabled', 0))
    await tick()
    expect(el.querySelector('h1')?.textContent).toContain('Cortado desde Home Assistant')
    expect(el.querySelector('[role="switch"]')).toBeNull()
  })
})

describe('CasaView: ajuste por entidad y actividad, solo para admins (#464)', () => {
  const accion = (id: number, extra: Partial<HaActionRow> = {}): HaActionRow => ({
    id,
    at: '2026-12-01T10:00:00+00:00',
    entity_id: 'light.salon',
    action: 'turn_on',
    outcome: 'ok',
    reason: null,
    actor: 'device',
    device: { id: 'd1', name: 'Tele' },
    user: null,
    ...extra,
  })

  it('un miembro no ve el selector ni la actividad, ni pide lo de admins', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount('member'), LUZ)
    expect(el.textContent).not.toContain('Actividad de la casa')
    expect(el.textContent).not.toContain('Desde Fogar')
    expect(boton(fila(el, 'light.salon'), 'Ajustes')).toBeUndefined()
    expect(getPolicies).not.toHaveBeenCalled()
    expect(getActions).not.toHaveBeenCalled()
  })

  it('los ajustes y la actividad siguen a los permisos que da el gateway, no al rol de la persona', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    // Dueño, pero este aparato no llega a tanto: ni lo ve ni lo pide.
    let el = await lista(await mount('owner', CASA), LUZ)
    expect(el.textContent).not.toContain('Actividad de la casa')
    expect(boton(fila(el, 'light.salon'), 'Ajustes')).toBeUndefined()
    expect(getPolicies).not.toHaveBeenCalled()
    expect(getActions).not.toHaveBeenCalled()
    // Con los permisos, lo ve (aunque el rol que guarda la web no se mire).
    apps.splice(0).forEach((a) => a.unmount())
    document.body.innerHTML = ''
    el = await lista(await mount('member', TODO), LUZ)
    expect(el.textContent).toContain('Actividad de la casa')
    expect(getActions).toHaveBeenCalled()
  })

  it('un admin elige «todo delicado» o «no se toca», y «según el catálogo» quita el ajuste', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount('admin'), LUZ)
    expect(el.querySelector('[data-testid="ajuste"]')).toBeNull()
    boton(fila(el, 'light.salon'), 'Ajustes').click()
    await tick()
    const selector = () => el.querySelector('[data-testid="ajuste"] select') as HTMLSelectElement
    expect(el.querySelector('[data-testid="ajuste"]')!.textContent).toContain('Desde Fogar')
    expect([...selector().options].map((o) => o.textContent?.trim())).toEqual(['Según el catálogo', 'Todo delicado', 'No se toca'])
    expect(selector().value).toBe('')
    const antes = getControls.mock.calls.length
    getPolicies.mockResolvedValue(conAjustes([{ entity_id: 'light.salon', mode: 'blocked', known: true, updated_at: 'x', updated_by_actor: 'machine', updated_by: null }]))
    selector().value = 'blocked'
    selector().dispatchEvent(new Event('change'))
    await tick()
    expect(putPolicy).toHaveBeenCalledWith('light.salon', 'blocked')
    expect(getControls.mock.calls.length).toBe(antes + 1)
    expect(selector().value).toBe('blocked')
    selector().value = ''
    selector().dispatchEvent(new Event('change'))
    await tick()
    expect(deletePolicy).toHaveBeenCalledWith('light.salon')
  })

  it('un ajuste con un modo desconocido se ve como «no se toca» y lo avisa', async () => {
    getPolicies.mockResolvedValue(conAjustes([{ entity_id: 'light.salon', mode: 'raro', known: false, updated_at: 'x', updated_by_actor: 'machine', updated_by: null }]))
    const el = await lista(await mount('owner'), LUZ)
    boton(fila(el, 'light.salon'), 'Ajustes').click()
    await tick()
    const ajuste = el.querySelector('[data-testid="ajuste"]') as HTMLElement
    expect((ajuste.querySelector('select') as HTMLSelectElement).value).toBe('blocked')
    expect(ajuste.textContent).toContain('no reconoce')
  })

  it('los ajustes de entidades que ya no están en HA se listan aparte para quitarlos', async () => {
    getPolicies.mockResolvedValue(conAjustes([{ entity_id: 'lock.vieja', mode: 'blocked', known: true, updated_at: 'x', updated_by_actor: 'machine', updated_by: null }]))
    const el = await lista(await mount('owner'), LUZ)
    const huerfanos = el.querySelector('[data-testid="ajustes-huerfanos"]') as HTMLElement
    expect(huerfanos.textContent).toContain('lock.vieja')
    boton(huerfanos, 'Quitar').click()
    await tick()
    expect(deletePolicy).toHaveBeenCalledWith('lock.vieja')
  })

  const CALDERA = entidad('switch.caldera', 'Caldera')
  const YAML = entidad('switch.yaml', 'Bomba')
  const ajusteDe = (entity_id: string, mode: string): HaPolicy => ({ entity_id, mode, known: true, updated_at: 'x', updated_by_actor: 'machine', updated_by: null })

  it('«Sin clasificar» lista lo desconocido y lo clasifica con un toque; lo nuevo entra solo', async () => {
    getPolicies.mockResolvedValue(conAjustes([], ['switch.caldera'], ['switch.caldera', 'switch.yaml']))
    const el = await lista(await mount('owner'), LUZ, CALDERA, YAML)
    const caja = () => el.querySelector('[data-testid="sin-clasificar"]') as HTMLElement
    expect(caja().querySelector('summary')!.textContent).toContain('2')
    expect(caja().textContent).not.toContain('Luz del salón')
    const [bomba, caldera] = [...caja().querySelectorAll('li')]
    const textos = (li: Element) => [...li.querySelectorAll('button')].map((b) => b.textContent?.trim())
    expect(textos(caldera!)).toEqual(['Cotidiana', 'Todo delicado', 'No se toca'])
    expect(textos(bomba!)).toEqual(['Todo delicado', 'No se toca']) // sin id en HA no se puede marcar
    getPolicies.mockResolvedValue(conAjustes([ajusteDe('switch.caldera', 'everyday')], ['switch.caldera'], ['switch.yaml']))
    boton(caldera!, 'Cotidiana').click()
    await tick()
    expect(putPolicy).toHaveBeenCalledWith('switch.caldera', 'everyday')
    expect(caja().querySelectorAll('li')).toHaveLength(1)
    getPolicies.mockResolvedValue(conAjustes([], ['switch.caldera', 'button.nuevo'], ['button.nuevo']))
    emit(casa(LUZ, CALDERA, entidad('button.nuevo', 'Botón nuevo')))
    await tick()
    expect(caja().textContent).toContain('Botón nuevo')
  })

  it('«Cotidiana» solo se ofrece a lo desconocido, y una que ya no vale no se enseña como puesta', async () => {
    getControls.mockResolvedValue({ 'switch.caldera': ON_OFF, 'switch.yaml': ON_OFF })
    getPolicies.mockResolvedValue(conAjustes([ajusteDe('switch.caldera', 'everyday'), ajusteDe('switch.yaml', 'everyday')], ['switch.caldera'], ['switch.yaml']))
    const el = await lista(await mount('owner'), CALDERA, YAML)
    const valor = async (id: string) => {
      boton(fila(el, id), 'Ajustes').click()
      await tick()
      return (fila(el, id).querySelector('[data-testid="ajuste"] select') as HTMLSelectElement).value
    }
    expect(await valor('switch.caldera')).toBe('everyday')
    expect(await valor('switch.yaml')).toBe('')
  })

  it('una «Cotidiana» oculta en HA, o que ya no vale, sale aparte para poder quitarla', async () => {
    getPolicies.mockResolvedValue(conAjustes([ajusteDe('switch.caldera', 'everyday'), ajusteDe('cover.garaje', 'everyday'), ajusteDe('light.salon', 'blocked')]))
    const el = await lista(await mount('owner'), LUZ, { ...CALDERA, hidden: true }, entidad('cover.garaje', 'Garaje', { device_class: 'garage' }))
    const aparte = el.querySelector('[data-testid="ajustes-huerfanos"]') as HTMLElement
    expect([...aparte.querySelectorAll('code')].map((c) => c.textContent)).toEqual(['switch.caldera', 'cover.garaje'])
    expect(aparte.textContent).toContain('Cotidiana')
  })

  it('quien no puede ajustar la casa no ve «Sin clasificar»', async () => {
    getPolicies.mockResolvedValue(conAjustes([], ['switch.caldera'], ['switch.caldera']))
    const el = await lista(await mount('admin', [...CASA, 'settings']), CALDERA)
    expect(el.querySelector('[data-testid="sin-clasificar"]')).toBeNull()
  })

  it('un fallo al guardar el ajuste enseña su mensaje fijo', async () => {
    putPolicy.mockRejectedValue(fallo(503, 'ha_unavailable'))
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    const el = await lista(await mount('owner'), LUZ)
    boton(fila(el, 'light.salon'), 'Ajustes').click()
    await tick()
    const selector = el.querySelector('[data-testid="ajuste"] select') as HTMLSelectElement
    selector.value = 'all_delicate'
    selector.dispatchEvent(new Event('change'))
    await tick()
    expect(toasts[0]!.title).toBe('Home Assistant no está disponible ahora.')
  })

  it('«Actividad de la casa»: lo de un aparato borrado no se achaca a la máquina', async () => {
    getActions.mockResolvedValue([accion(5, { device: null, user: null }), accion(4, { actor: 'machine', device: null })])
    const el = await lista(await mount('owner'), LUZ)
    const filas = [...el.querySelectorAll('[data-testid="actividad"] li')].map((li) => li.textContent)
    expect(filas[0]).toContain('aparato borrado')
    expect(filas[0]).not.toContain('máquina')
    expect(filas[1]).toContain('máquina')
    expect(filas[1]).not.toContain('aparato borrado')
  })

  it('«Actividad de la casa»: quién, qué y cómo acabó; «máquina» si fue la máquina', async () => {
    getActions.mockResolvedValue([
      accion(3, { actor: 'machine', device: null, action: 'turn_off', outcome: 'ha_timeout' }),
      accion(2, { entity_id: 'lock.vieja', action: 'unlock', outcome: 'denied', reason: 'delicate_requires_admin', user: { id: 'u1', name: 'Ana' } }),
      accion(1, { outcome: 'ha_action_failed', reason: 'not_allowed' }),
    ])
    const el = await lista(await mount('owner'), LUZ)
    const actividad = el.querySelector('[data-testid="actividad"]') as HTMLElement
    expect(actividad.querySelector('h2')!.textContent).toContain('Actividad de la casa')
    const filas = [...actividad.querySelectorAll('li')].map((li) => li.textContent)
    expect(filas).toHaveLength(3)
    expect(filas[2]).toContain('HA la rechazó · ¿expuesta a Assist?')
    expect(filas[0]).toContain('máquina')
    expect(filas[0]).toContain('Apagar')
    expect(filas[0]).toContain('Luz del salón')
    expect(filas[0]).toContain('HA no contestó')
    expect(filas[1]).toContain('Tele')
    expect(filas[1]).toContain('Ana')
    expect(filas[1]).toContain('lock.vieja')
    expect(filas[1]).toContain('Solo admins')
    expect(boton(actividad, 'Ver más')).toBeUndefined()
  })

  it('la actividad se ve aunque Home Assistant no esté', async () => {
    getActions.mockResolvedValue([accion(1)])
    const el = await mount('owner')
    emit(status('disconnected', 0))
    await tick()
    expect(el.querySelector('[data-testid="actividad"]')!.textContent).toContain('light.salon')
  })

  it('«Ver más» pide la página anterior por before', async () => {
    const pagina = (desde: number) => Array.from({ length: ha.ACTIONS_PAGE }, (_, i) => accion(desde - i))
    getActions.mockResolvedValueOnce(pagina(100)).mockResolvedValueOnce([accion(5)])
    const el = await lista(await mount('owner'), LUZ)
    const actividad = el.querySelector('[data-testid="actividad"]') as HTMLElement
    boton(actividad, 'Ver más').click()
    await tick()
    expect(getActions).toHaveBeenLastCalledWith(100 - ha.ACTIONS_PAGE + 1)
    expect(actividad.querySelectorAll('li')).toHaveLength(ha.ACTIONS_PAGE + 1)
    expect(boton(actividad, 'Ver más')).toBeUndefined()
  })

  it('tras una orden propia, la actividad trae lo nuevo sin perder lo ya visto', async () => {
    getControls.mockResolvedValue({ 'light.salon': ON_OFF })
    getActions.mockResolvedValueOnce([accion(1)]).mockResolvedValueOnce([accion(2), accion(1)])
    const el = await lista(await mount('owner'), LUZ)
    ;(fila(el, 'light.salon').querySelector('[role="switch"]') as HTMLButtonElement).click()
    await tick()
    expect(el.querySelectorAll('[data-testid="actividad"] li')).toHaveLength(2)
  })
})
