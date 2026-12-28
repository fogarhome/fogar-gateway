import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { HaEntity, HaReach, HaRule, RoleRow, UserRow } from '@/api/types'
import { Yo } from '@/lib/roles'
import { toast } from '@/lib/toasts'
import type { Permission } from '@/stores/session'
import ReglasCasa from './ReglasCasa.vue'

vi.mock('@/api/haControl', () => ({ getRules: vi.fn(), getHouse: vi.fn(), getReach: vi.fn(), createRule: vi.fn(), deleteRule: vi.fn() }))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const ha = vi.mocked(await import('@/api/haControl'))

const rol = (id: string, name: string, permissions: Permission[]): RoleRow => ({ id, name, permissions, builtin: true, adjusted: false, people: 1 })
const MIEMBRO = rol('member', 'Miembro', ['house.view', 'house.control', 'chat'])
const ADMIN = rol('admin', 'Administrador', ['house.view', 'house.control', 'chat', 'people', 'roles'])
const JOAN = { id: 'u1', display_name: 'Joan', role: 'member', role_id: null } as UserRow
const ent = (entity_id: string, name: string, area_id: string | null, extra: Partial<HaEntity> = {}) =>
  ({ entity_id, name, area_id, domain: entity_id.split('.')[0], device_id: null, hidden: false, registry_id: `r-${entity_id}`, ...extra }) as HaEntity
const CASA = {
  as_of: '', floors: [], labels: [],
  areas: [{ area_id: 'dorm', name: 'Dormitorio' }, { area_id: 'salon', name: 'Salón' }, { area_id: 'vacia', name: 'Trastero' }],
  devices: [{ id: 'd1', name: 'Conga' }],
  entities: [
    ent('light.mesilla', 'Mesilla', 'dorm'), ent('cover.persiana', 'Persiana', 'dorm'), ent('light.salon', 'Lámpara', 'salon'),
    ent('switch.cafetera', 'Cafetera', null), ent('light.oculta', 'Oculta', 'dorm', { hidden: true }), ent('sensor.temp', 'Temperatura', 'dorm'),
  ],
} as unknown as Awaited<ReturnType<typeof ha.getHouse>>
const LIBRE: HaReach = { can: ['light.mesilla', 'cover.persiana', 'light.salon', 'light.oculta'], cannot: ['switch.cafetera'], restricted: false, speaks: true }
const regla = (id: string, extra: Partial<HaRule>): HaRule => ({
  id, user_id: null, role: null, target: 'all', entity_id: null, registry_id: null, device_id: null, area_id: null, domain: null, effect: 'deny', ...extra,
})

const flush = async () => {
  for (let i = 0; i < 12; i++) await nextTick()
}
let quitar: (() => void) | null = null
async function montar(props: { persona?: UserRow; rol?: RoleRow; edita?: boolean } = { persona: JOAN }, permisos: Permission[] = ADMIN.permissions) {
  setActivePinia(createPinia())
  const el = document.createElement('div')
  document.body.append(el)
  const yo = new Yo('yo', true, permisos, null, { permissions: [], roles: [MIEMBRO, ADMIN] })
  const app = createApp(ReglasCasa, { yo, rol: MIEMBRO, edita: true, ...props })
  app.mount(el)
  quitar = () => (app.unmount(), el.remove())
  await flush()
  return el
}
const filas = (el: Element) => [...el.querySelectorAll('.regla')].map((f) => f.textContent!.replace(/\s+/g, ' ').trim())
const boton = (el: Element, texto: string) => [...el.querySelectorAll('button')].find((b) => b.textContent?.trim() === texto)
const pulsar = async (b: HTMLElement | undefined) => {
  b!.click()
  await flush()
}
const elegir = async (el: Element, etiqueta: string, valor: string) => {
  const s = el.querySelector<HTMLSelectElement>(`select[aria-label="${etiqueta}"]`)!
  s.value = valor
  s.dispatchEvent(new Event('change'))
  await flush()
}

beforeEach(() => {
  vi.clearAllMocks()
  ha.getRules.mockResolvedValue([])
  ha.getHouse.mockResolvedValue(CASA)
  ha.getReach.mockResolvedValue(LIBRE)
  ha.createRule.mockResolvedValue(regla('n', {}))
  ha.deleteRule.mockResolvedValue(undefined)
})
afterEach(() => {
  quitar?.()
  quitar = null
})

describe('ReglasCasa: lo que hay', () => {
  it('cuenta lo que puede y lo que no, sin lo oculto, y dice cuáles', async () => {
    const el = await montar()
    expect(ha.getReach).toHaveBeenCalledWith({ user_id: 'u1' })
    expect(el.querySelector('summary')?.textContent).toContain('Puede tocar 3 aparatos y 1 no.')
    expect(el.querySelector('.lista-no')?.textContent).toContain('Cafetera')
    expect(el.textContent).not.toContain('Tampoco puede usar escenas')
    expect(el.querySelector('details')?.textContent).toContain('No puede tocar:')
    expect(el.textContent).toContain('Todavía no hay ninguna.')
    expect(el.textContent).not.toContain('Fogar TV')
  })

  it('nombra cada clase de regla, las suyas y las de su rol', async () => {
    ha.getRules.mockResolvedValue([
      regla('1', { user_id: 'u1', target: 'area', area_id: 'dorm' }),
      regla('2', { user_id: 'u1', target: 'entity', entity_id: 'cover.vieja', registry_id: 'r-cover.persiana', effect: 'allow' }),
      regla('3', { user_id: 'u1', target: 'area_domain', area_id: 'dorm', domain: 'light' }),
      regla('4', { user_id: 'u1', target: 'device', device_id: 'd1' }),
      regla('5', { user_id: 'u1' }),
      regla('6', { role: 'member', target: 'domain', domain: 'climate' }),
      regla('7', { user_id: 'otra', target: 'domain', domain: 'lock' }),
      regla('8', { role: 'admin', target: 'domain', domain: 'lock' }),
    ])
    ha.getReach.mockResolvedValue({ ...LIBRE, restricted: true, speaks: false })
    const el = await montar()
    expect(filas(el)).toEqual([
      'No puedeDormitorioToda la habitación · 2 aparatosQuitar',
      'Sí puedePersianaExcepción dentro de «Dormitorio»Quitar',
      'No puedeLuces · DormitorioSolo los de esa habitación · 1 aparatoQuitar',
      'No puedeCongaTodo lo que lleva · 0 aparatosQuitar',
      'No puedeToda la casa4 aparatosQuitar',
      'No puedeTermostatos y aireLo dice su rol, Miembro; si chocan, manda la suyaEn el rol',
    ])
    expect(el.textContent).toContain('Tampoco puede usar escenas')
    expect(el.textContent).toContain('si su rol lo deja o si está marcado «Cotidiana» en Casa')
    expect(el.textContent).toContain('No cubren lo que un agente haga con Fogar TV')
    expect(el.textContent).toContain('puede leer, pero no escribir')
  })

  it('con Home Assistant caído se ven y se quitan, pero no se añaden', async () => {
    ha.getHouse.mockRejectedValue(new ApiError('not-configured', 503, 'ha_unavailable'))
    ha.getReach.mockRejectedValue(new ApiError('not-configured', 503, 'ha_unavailable'))
    ha.getRules.mockResolvedValue([regla('1', { user_id: 'u1', target: 'entity', entity_id: 'light.x' })])
    const el = await montar()
    expect(filas(el)[0]).toContain('light.x')
    expect(el.querySelector('form')).toBeNull()
    expect(el.textContent).toContain('puedes quitar reglas, pero no añadir')
    expect(el.textContent).toContain('Ahora no puedo contar qué puede tocar.')
    await pulsar(boton(el, 'Quitar'))
    expect(ha.deleteRule).toHaveBeenCalledWith('1')
    ha.getHouse.mockResolvedValue(CASA)
    ha.getReach.mockResolvedValue(LIBRE)
    await pulsar(boton(el, 'Reintentar'))
    expect(el.querySelector('summary')).not.toBeNull()
  })

  it('con Home Assistant caído, a quien solo lee no le habla de quitar ni de añadir', async () => {
    ha.getHouse.mockRejectedValue(new ApiError('not-configured', 503, 'ha_unavailable'))
    const el = await montar({ persona: JOAN, edita: false })
    expect(el.textContent).toContain('Home Assistant no está disponible ahora.')
    expect(el.textContent).not.toContain('pero no añadir')
  })

  it('una excepción dentro de toda la casa', async () => {
    ha.getRules.mockResolvedValue([
      regla('1', { user_id: 'u1' }),
      regla('2', { user_id: 'u1', target: 'entity', entity_id: 'light.salon', effect: 'allow' }),
    ])
    expect(filas(await montar())[1]).toContain('Excepción dentro de «Toda la casa»')
  })

  it('un permiso que no cambia nada se dice', async () => {
    ha.getRules.mockResolvedValue([regla('1', { user_id: 'u1', target: 'entity', entity_id: 'switch.cafetera', effect: 'allow' })])
    expect(filas(await montar())[0]).toContain('Sigue sin poder')
  })

  it('lo que ya no está en Home Assistant se dice', async () => {
    ha.getRules.mockResolvedValue([regla('1', { user_id: 'u1', target: 'area', area_id: 'borrada' })])
    expect(filas(await montar())[0]).toContain('Habitación «borrada»Ya no está en Home Assistant')
  })

  it('un rol que no controla la casa: se dice, sin ofrecer nada', async () => {
    const el = await montar({ rol: rol('r1', 'Charla', ['chat']) })
    expect(ha.getReach).toHaveBeenCalledWith({ role: 'r1' })
    expect(el.textContent).toContain('no deja controlar la casa')
    expect(el.querySelector('form')).toBeNull()
  })

  it('un rol que no controla la casa pero tiene reglas: hoy no cambian nada', async () => {
    ha.getRules.mockResolvedValue([regla('1', { role: 'r1' })])
    const el = await montar({ rol: rol('r1', 'Charla', ['chat']) })
    expect(el.textContent).toContain('estas reglas no cambian nada ahora')
  })

  it('quien no las puede cambiar solo las lee', async () => {
    ha.getRules.mockResolvedValue([regla('1', { user_id: 'u1' })])
    ha.getReach.mockResolvedValue({ ...LIBRE, restricted: true })
    const el = await montar({ persona: JOAN, edita: false })
    expect(el.textContent).not.toContain('Puedes permitir')
    expect(filas(el)).toHaveLength(1)
    expect(el.querySelector('form')).toBeNull()
    expect(boton(el, 'Quitar')).toBeUndefined()
  })

  it('sin poder ver la casa no la pide', async () => {
    const el = await montar({ persona: JOAN }, ['roles', 'people'])
    expect(ha.getHouse).not.toHaveBeenCalled()
    expect(el.textContent).toContain('hace falta poder ver la casa')
    quitar?.()
    const otro = await montar({ persona: JOAN, edita: false }, ['roles', 'people'])
    expect(otro.textContent).not.toContain('hace falta poder ver la casa')
  })
})

describe('ReglasCasa: poner y quitar', () => {
  it('la primera prohibición avisa antes de lo que trae', async () => {
    const el = await montar()
    const sitios = [...el.querySelectorAll('select[aria-label="Cuál"] option')].map((o) => o.textContent)
    expect(sitios).toEqual(['Elige una habitación', 'Dormitorio', 'Salón'])
    expect(boton(el, 'Añadir')?.disabled).toBe(true)
    await elegir(el, 'Cuál', 'dorm')
    await pulsar(boton(el, 'Añadir'))
    expect(ha.createRule).not.toHaveBeenCalled()
    const aviso = el.querySelector('[role=alertdialog]')!
    expect(aviso.textContent).toContain('Joan tampoco podrá usar escenas')
    expect(aviso.textContent).toContain('podrá leer, pero no escribir')
    expect(aviso.textContent).not.toContain('Tampoco podrá cambiar')
    expect(aviso.textContent).not.toContain('uno a uno')
    await pulsar(aviso.querySelector<HTMLElement>('[data-testid=aceptar]')!)
    expect(ha.createRule).toHaveBeenCalledWith({ user_id: 'u1', target: 'area', effect: 'deny', area_id: 'dorm' })
    expect(ha.getRules).toHaveBeenCalledTimes(2)
  })

  it('a quien gestiona personas le dice que dejará de poder', async () => {
    const el = await montar({ persona: JOAN, rol: ADMIN })
    await elegir(el, 'Qué parte de la casa', 'all')
    await pulsar(boton(el, 'Añadir'))
    expect(el.querySelector('[role=alertdialog]')?.textContent).toContain('Tampoco podrá cambiar a las personas que controlan la casa, ni sus aparatos')
  })

  it('en Miembro habla de los aparatos de la casa y no de dejar de escribir', async () => {
    const el = await montar({ rol: MIEMBRO })
    await elegir(el, 'Qué parte de la casa', 'domain')
    await elegir(el, 'Cuál', 'light')
    await pulsar(boton(el, 'Añadir'))
    const aviso = el.querySelector('[role=alertdialog]')!
    expect(aviso.textContent).toContain('también para lo que se pida desde la tele o los altavoces compartidos')
    expect(aviso.textContent).not.toContain('no escribir')
    await pulsar(aviso.querySelector<HTMLElement>('[data-testid=aceptar]')!)
    expect(ha.createRule).toHaveBeenCalledWith({ role: 'member', target: 'domain', effect: 'deny', domain: 'light' })
  })

  it('un permiso para un aparato es siempre de esa entidad, y no avisa', async () => {
    ha.getReach.mockResolvedValue({ ...LIBRE, restricted: true, speaks: false })
    const el = await montar()
    await elegir(el, 'Puede o no puede', 'allow')
    await elegir(el, 'Qué parte de la casa', 'entity')
    expect([...el.querySelectorAll('optgroup')].map((g) => g.label)).toEqual(['Dormitorio', 'Salón', 'Sin habitación'])
    await elegir(el, 'Cuál', 'switch.cafetera')
    await pulsar(boton(el, 'Añadir'))
    expect(ha.createRule).toHaveBeenCalledWith({ user_id: 'u1', target: 'entity', effect: 'allow', entity_id: 'switch.cafetera' })
  })

  it('un rechazo se explica y se vuelve a leer lo que hay', async () => {
    ha.getReach.mockResolvedValue({ ...LIBRE, restricted: true, speaks: false })
    ha.createRule.mockRejectedValue(new ApiError('conflict', 409, 'rule_exists'))
    const el = await montar()
    await elegir(el, 'Cuál', 'dorm')
    await pulsar(boton(el, 'Añadir'))
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido hacerlo', expect.stringContaining('Ya hay una regla'))
    expect(ha.getRules).toHaveBeenCalledTimes(2)
  })

  it('el aviso, la fila y el recuento cambian a la vez, y nada se puede pulsar hasta entonces', async () => {
    ha.getRules.mockResolvedValue([regla('1', { user_id: 'u1' })])
    const el = await montar()
    let leer!: (r: HaRule[]) => void
    ha.getRules.mockReturnValue(new Promise((r) => (leer = r)))
    await pulsar(boton(el, 'Quitar'))
    expect(ha.deleteRule).toHaveBeenCalled()
    expect(toast).not.toHaveBeenCalled()
    expect(boton(el, 'Quitar')?.disabled).toBe(true)
    expect(boton(el, 'Añadir')?.disabled).toBe(true)
    expect(el.querySelector('.giro')).toBeNull()
    leer([])
    await flush()
    expect(toast).toHaveBeenCalledWith('ok', 'Regla quitada')
    expect(filas(el)).toEqual([])
  })

  it('al quitar, el foco va al título y no al siguiente «Quitar»', async () => {
    ha.getRules.mockResolvedValue([regla('1', { user_id: 'u1' }), regla('2', { user_id: 'u1', target: 'domain', domain: 'light' })])
    const el = await montar()
    ha.getRules.mockResolvedValue([regla('2', { user_id: 'u1', target: 'domain', domain: 'light' })])
    boton(el, 'Quitar')!.focus()
    await pulsar(boton(el, 'Quitar'))
    expect(document.activeElement).toBe(el.querySelector('h3'))
  })

  it('al añadir, el foco va a «cuál», o al título si no lo hay; y no se le quita a quien ya está en otro sitio', async () => {
    ha.getReach.mockResolvedValue({ ...LIBRE, restricted: true, speaks: false })
    const el = await montar()
    await elegir(el, 'Cuál', 'dorm')
    boton(el, 'Añadir')!.focus()
    await pulsar(boton(el, 'Añadir'))
    expect(document.activeElement).toBe(el.querySelector('select[aria-label="Cuál"]'))
    await elegir(el, 'Qué parte de la casa', 'all')
    ;(document.activeElement as HTMLElement).blur()
    await pulsar(boton(el, 'Añadir'))
    expect(document.activeElement).toBe(el.querySelector('h3'))
    const parte = el.querySelector<HTMLElement>('select[aria-label="Qué parte de la casa"]')!
    parte.focus()
    await pulsar(boton(el, 'Añadir'))
    expect(document.activeElement).toBe(parte)
  })
})
