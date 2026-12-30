import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { AgentRow, RoleRow, UserRole, UserRow } from '@/api/types'
import { toast } from '@/lib/toasts'
import { type Permission, useSessionStore } from '@/stores/session'
import AgentesView from './AgentesView.vue'

vi.mock('@/api/admin', () => ({
  listAgents: vi.fn(),
  createAgent: vi.fn(),
  updateAgent: vi.fn(),
  retryManagedAgent: vi.fn(),
  deleteAgent: vi.fn(),
  recoverAgent: vi.fn(),
  recoverUser: vi.fn(),
  createOwnAgent: vi.fn(),
  getAgentModels: vi.fn(),
  listUsers: vi.fn(),
  listRoles: vi.fn(),
  updateUser: vi.fn(),
}))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const admin = vi.mocked(await import('@/api/admin'))

const rol = (id: string, name: string): RoleRow => ({ id, name, permissions: [], builtin: true, adjusted: false, people: 0 })
const user = (id: string, name: string, allowed: string[] | null, extra: Partial<UserRow> = {}): UserRow => ({
  id, username: id, display_name: name, role: 'member', role_id: null, agent: allowed?.[0] ?? null, allowed_agents: allowed,
  is_active: true, created_at: '2026-12-01T10:00:00Z', effective_agent: null, agent_shared: false, ...extra,
})
const agente = (id: string, extra: Partial<AgentRow> = {}): AgentRow => ({
  id, name: null, default: false, model: 'uno', terminal: 'none', files: 'none', kind: 'common', user_id: null, state: 'ready',
  reason: null, tools: ['web', 'tv', 'home', 'reminders'], people: [], household: true, ...extra,
})
const COCINA = agente('cocina', { name: 'Cocina' })
const JOAN = agente('joan', { name: 'Joan', kind: 'own', user_id: 'joan', household: false })
const JOTA = agente('jota', { name: 'Jota', default: true, terminal: 'server', files: 'server', kind: 'unmanaged', state: null, tools: null, people: ['yo'] })
const GENTE = [
  user('yo', 'Yo', null, { role: 'owner' }),
  user('ana', 'Ana', ['jota', 'cocina']),
  user('joan', 'Joan', ['joan'], { own_agent: { id: 'joan', state: 'ready', reason: null, model: null } }),
  user('leo', 'Leo', ['jota']),
]
const flush = async () => {
  for (let i = 0; i < 12; i++) await nextTick()
}

let quitar: (() => void) | null = null
async function mount(role: UserRole = 'owner') {
  const el = document.createElement('div')
  document.body.append(el)
  const pinia = createPinia()
  setActivePinia(pinia)
  useSessionStore().signIn('tok', 'este', { id: 'yo', username: 'yo', display_name: 'Yo', role }, false, ['people', 'agents'] as Permission[])
  const app = createApp(AgentesView).use(pinia).component('RouterLink', { props: ['to'], template: '<a :href="to"><slot /></a>' })
  app.mount(el)
  quitar = () => (app.unmount(), el.remove())
  await flush()
  return el
}
const boton = (el: Element, texto: string) =>
  [...el.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent)?.trim() === texto) as HTMLButtonElement
const pulsar = async (el: Element, texto: string) => {
  boton(el, texto).click()
  await flush()
}
const abrir = async (el: Element, nombre: string) => {
  ;([...el.querySelectorAll('.lista button')].find((b) => b.textContent?.trim().startsWith(nombre)) as HTMLButtonElement).click()
  await flush()
}
const campo = (el: Element, etiqueta: string) =>
  [...el.querySelectorAll('.detalle label')].find((l) => l.textContent?.trim().startsWith(etiqueta))?.parentElement?.querySelector('input') as HTMLInputElement
const radio = (el: Element, t: string) => [...el.querySelectorAll('label.radio')].find((l) => l.textContent?.trim().startsWith(t))!.querySelector('input')!
const poner = async (input: HTMLInputElement | HTMLSelectElement, valor: string) => {
  input.value = valor
  input.dispatchEvent(new Event(input instanceof HTMLSelectElement ? 'change' : 'input'))
  await flush()
}
const uso = (el: Element, g: string) => el.querySelector<HTMLInputElement>(`[data-uso=${g}]`)!
const alternar = async (el: Element, g: string) => {
  uso(el, g).click()
  await flush()
}
const id = (el: Element, x: string) => el.querySelector<HTMLSelectElement>(`[data-testid=${x}]`)!
const texto = (el: Element | null) => el?.textContent?.replace(/\s+/g, ' ').trim() ?? ''
const titulo = (el: Element) => texto(el.querySelector('.detalle h2'))

beforeEach(() => {
  vi.clearAllMocks()
  admin.listAgents.mockResolvedValue([COCINA, JOAN, JOTA])
  admin.listUsers.mockResolvedValue(GENTE)
  admin.listRoles.mockResolvedValue({ permissions: [], roles: [rol('owner', 'Dueño'), rol('admin', 'Administrador'), rol('member', 'Miembro')] })
  admin.getAgentModels.mockResolvedValue({ default: 'dos', models: ['dos', 'tres'] })
})
afterEach(() => {
  quitar?.()
  quitar = null
  vi.useRealTimers()
})

describe('Agentes: la lista', () => {
  it('separa comunes, de una persona y sin gestionar, y dice quién usa cada uno', async () => {
    const el = await mount()
    expect([...el.querySelectorAll('.lista section')].map(texto)).toEqual([
      'ComunesCocinaLo usan Yo, Ana y la casa',
      'De una personaJoanSolo Joan',
      'De OpenClaw, sin gestionarJotaPor defecto · abre la terminal del servidor',
    ])
    expect(titulo(el)).toBe('Cocina')
  })

  it('ordena siempre igual: el de por defecto, luego por nombre y por id', async () => {
    const de = (id: string, name: string, x = {}) => agente(id, { name, kind: 'unmanaged', state: null, tools: null, ...x })
    admin.listAgents.mockResolvedValue([de('z', 'Óscar'), de('b', 'Pía'), de('a', 'Pía', { terminal: 'server' }), de('y', 'Zoe', { default: true })])
    const el = await mount()
    expect([...el.querySelectorAll('.lista .entrada')].map(texto)).toEqual([
      'ZoePor defecto · sin terminal', 'ÓscarSin terminal', 'PíaAbre la terminal del servidor', 'PíaSin terminal',
    ])
  })

  it('con OpenClaw sin contestar lo dice y deja reintentar', async () => {
    admin.listAgents.mockRejectedValueOnce(new ApiError('not-configured', 503, 'orchestrator_unavailable'))
    const el = await mount()
    expect(texto(el.querySelector('[role=alert]'))).toContain('OpenClaw no responde')
    await pulsar(el, 'Reintentar')
    expect(titulo(el)).toBe('Cocina')
  })

  it('los que no creó Fogar y los de alguien borrado solo se enseñan', async () => {
    admin.listAgents.mockResolvedValue([JOTA, agente('eva', { kind: 'own', household: false })])
    const el = await mount()
    await abrir(el, 'Jota')
    expect(texto(el.querySelector('.detalle'))).toContain('se cambia en OpenClaw')
    expect(el.querySelectorAll('.detalle :is(input, select)')).toHaveLength(0)
    await abrir(el, 'eva')
    expect(texto(el.querySelector('.detalle'))).toMatch(/Su persona ya no está.*Dónde ejecuta.*Quién lo usa.*Nadie ahora mismo/)
    expect(el.querySelectorAll('.detalle :is(input, select)')).toHaveLength(0)
  })
})

describe('Agentes: volver a leer', () => {
  it('con la lista ya cargada, reintentar no abre otro ni pierde lo escrito', async () => {
    const el = await mount()
    await abrir(el, 'Joan')
    await poner(campo(el, 'Nombre'), 'Juan')
    admin.updateAgent.mockResolvedValue({ id: 'joan', state: 'ready', reason: null })
    admin.listAgents.mockRejectedValueOnce(new ApiError('not-configured', 503, 'orchestrator_unavailable'))
    await pulsar(el, 'Guardar')
    expect(el.querySelector('[role=alert]')).not.toBeNull()
    await poner(campo(el, 'Nombre'), 'Juanito')
    let soltar = (_: AgentRow[]) => {}
    admin.listAgents.mockReturnValueOnce(new Promise((r) => (soltar = r)))
    await pulsar(el, 'Reintentar')
    expect(boton(el, 'Reintentar').disabled).toBe(true)
    soltar([COCINA, JOAN, JOTA])
    await flush()
    expect(titulo(el)).toBe('Joan')
    expect(campo(el, 'Nombre').value).toBe('Juanito')
  })
})

describe('Agentes: cambiar uno', () => {
  it('manda solo lo que cambia; el modelo que tiene sale aunque no esté en la lista', async () => {
    admin.updateAgent.mockResolvedValue({ id: 'cocina', state: 'ready', reason: null })
    const el = await mount()
    expect([...id(el, 'modelo').options].map((o) => o.value)).toEqual(['uno', 'dos', 'tres'])
    expect(boton(el, 'Guardar')).toBeUndefined()
    const zona = el.querySelector('.detalle [data-zona=guardar]')!
    expect(texto(zona)).toBe('')
    await poner(campo(el, 'Nombre'), 'Chef')
    expect(texto(el.querySelector('.guardar'))).not.toContain('segundos')
    expect(el.querySelector('.detalle [data-zona=guardar]')).toBe(zona)
    expect(texto(zona)).toBe('Cambios sin guardar.')
    expect(el.querySelector('.guardar [role=status] > [aria-hidden=true]')).not.toBeNull() // no se lee dos veces
    await pulsar(el, 'Guardar')
    expect(admin.updateAgent).toHaveBeenCalledWith('cocina', { name: 'Chef' })
  })

  it('cambiar lo que puede usar avisa antes de que dejará de contestar; sin nada no se guarda', async () => {
    admin.updateAgent.mockResolvedValue({ id: 'cocina', state: 'pending', reason: null })
    const el = await mount()
    await alternar(el, 'tv')
    expect(texto(el.querySelector('.guardar'))).toContain('unos segundos')
    for (const g of ['web', 'home', 'reminders']) await alternar(el, g)
    expect(boton(el, 'Guardar').disabled).toBe(true)
    await alternar(el, 'home')
    await pulsar(el, 'Guardar')
    expect(admin.updateAgent).toHaveBeenCalledWith('cocina', { tools: ['home'] })
  })

  it('mientras se prepara no se cambia, y se entera solo de que ya está', async () => {
    vi.useFakeTimers()
    admin.listAgents.mockResolvedValueOnce([{ ...COCINA, state: 'pending' }])
    const el = await mount()
    expect(texto(el.querySelector('.detalle'))).toContain('Preparando')
    expect(el.querySelector<HTMLFieldSetElement>('.detalle fieldset')!.disabled).toBe(true)
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(el.querySelector<HTMLFieldSetElement>('.detalle fieldset')!.disabled).toBe(false)
  })

  it('mirar cómo van los demás no pierde lo que hay sin guardar', async () => {
    vi.useFakeTimers()
    admin.listAgents.mockResolvedValue([COCINA, { ...JOAN, state: 'pending' }])
    const el = await mount()
    await poner(campo(el, 'Nombre'), 'Chef')
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(admin.listAgents.mock.calls.length).toBeGreaterThan(1)
    expect(campo(el, 'Nombre').value).toBe('Chef')
  })

  it('mientras se prepara dice que seguirá solo si OpenClaw está apagado, en una zona que siempre está', async () => {
    vi.useFakeTimers()
    admin.listAgents.mockResolvedValueOnce([{ ...COCINA, state: 'pending' }])
    const el = await mount()
    const zona = el.querySelector('.detalle [data-zona=estado]')!
    expect(zona.getAttribute('aria-live')).toBe('polite')
    expect(texto(zona)).toContain('Si OpenClaw está apagado, seguirá solo')
    expect(boton(el, 'Reintentar')).toBeUndefined()
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(el.querySelector('.detalle [data-zona=estado]')).toBe(zona)
    expect(texto(zona)).toBe('Listo')
  })

  it('sin permiso en OpenClaw está parado, no preparándose', async () => {
    admin.listAgents.mockResolvedValue([{ ...COCINA, state: 'pending', reason: 'no_admin' }])
    const el = await mount()
    expect(texto(el.querySelector('.lista section'))).toContain('Necesita atención')
    expect(texto(el.querySelector('.detalle'))).toContain('Parado')
    expect(texto(el)).not.toContain('Preparando')
  })

  it('un guardado que falla devuelve el foco a su botón', async () => {
    admin.updateAgent.mockImplementation(async () => {
      ;(document.activeElement as HTMLElement).blur() // el navegador lo suelta al desactivarse
      throw new ApiError('conflict', 409, 'agent_not_ready')
    })
    const el = await mount()
    await poner(campo(el, 'Nombre'), 'Chef')
    boton(el, 'Guardar').focus()
    await pulsar(el, 'Guardar')
    expect(document.activeElement).toBe(boton(el, 'Guardar'))
  })

  it('sigue bloqueado hasta releer, y queda libre también si releer falla', async () => {
    admin.updateAgent.mockResolvedValue({ id: 'cocina', state: 'ready', reason: null })
    const el = await mount()
    await poner(campo(el, 'Nombre'), 'Chef')
    let fallar = (_: Error) => {}
    admin.listAgents.mockReturnValueOnce(new Promise((_, no) => (fallar = no)))
    await pulsar(el, 'Guardar')
    expect(boton(el, 'Guardar').disabled).toBe(true)
    fallar(new ApiError('not-configured', 503, 'orchestrator_unavailable'))
    await flush()
    expect(el.querySelector<HTMLFieldSetElement>('.detalle fieldset')!.disabled).toBe(false)
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
  })

  it('si mientras se relee se abre otro, no devuelve al guardado', async () => {
    admin.updateAgent.mockResolvedValue({ id: 'cocina', state: 'ready', reason: null })
    const el = await mount()
    await poner(campo(el, 'Nombre'), 'Chef')
    let soltar = (_: AgentRow[]) => {}
    admin.listAgents.mockReturnValueOnce(new Promise((r) => (soltar = r)))
    await pulsar(el, 'Guardar')
    await abrir(el, 'Joan')
    soltar([COCINA, JOAN, JOTA])
    await flush()
    expect(titulo(el)).toBe('Joan')
  })

  it('si alguien lo abrió, explica por qué está parado y lo vuelve a limitar', async () => {
    admin.listAgents.mockResolvedValue([{ ...COCINA, state: 'pending', reason: 'agent_changed' }])
    admin.retryManagedAgent.mockResolvedValue({ id: 'cocina', state: 'pending', reason: null })
    const el = await mount()
    expect(texto(el.querySelector('.detalle'))).toContain('Puede más de lo que debería')
    boton(el, 'Volver a limitarlo').focus()
    await pulsar(el, 'Volver a limitarlo')
    expect(admin.retryManagedAgent).toHaveBeenCalledWith('cocina')
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
  })

  it('lo que puede usar mi propio agente no lo cambio yo; con agentes limitados, tampoco un común ajeno', async () => {
    admin.listAgents.mockResolvedValue([COCINA, { ...JOAN, user_id: 'yo' }])
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', ['joan'], { role: 'admin' })])
    const el = await mount('admin')
    expect(el.querySelector<HTMLFieldSetElement>('.detalle fieldset')!.disabled).toBe(true)
    await abrir(el, 'Joan')
    expect(el.querySelector<HTMLFieldSetElement>('.detalle fieldset')!.disabled).toBe(false)
    expect(uso(el, 'web').disabled).toBe(true)
  })
})

describe('Agentes: quién usa uno común', () => {
  it('se añade a alguien al momento, con lo que tiene ahora y no lo que se leyó al entrar', async () => {
    admin.updateUser.mockResolvedValue(GENTE[3]!)
    const el = await mount()
    expect([...id(el, 'anadir').options].map((o) => o.value)).toEqual(['', 'joan', 'leo'])
    admin.listUsers.mockResolvedValue(GENTE.map((u) => (u.id === 'leo' ? user('leo', 'Leo', ['jota', 'dev'], { agent: 'dev' }) : u)))
    await poner(id(el, 'anadir'), 'leo')
    expect(admin.updateUser).not.toHaveBeenCalled() // elegir no da acceso: lo da el botón
    await pulsar(el, 'Añadir')
    expect(admin.updateUser).toHaveBeenCalledWith('leo', { allowed_agents: ['jota', 'dev', 'cocina'], agent: 'dev' })
  })

  it('se le quita; si era el que la atendía, pasa a otro de los suyos', async () => {
    admin.updateUser.mockResolvedValue(GENTE[1]!)
    admin.listUsers.mockResolvedValue([GENTE[0]!, user('ana', 'Ana', ['jota', 'cocina'], { agent: 'cocina' })])
    const el = await mount()
    boton(el, 'Quitar a Ana').focus()
    await pulsar(el, 'Quitar a Ana')
    expect(texto(document.activeElement)).toBe('Quién lo usa')
    expect(admin.updateUser).toHaveBeenCalledWith('ana', { allowed_agents: ['jota'], agent: 'jota' })
    expect(boton(el, 'Quitar a Yo')).toBeUndefined()
  })

  it('si es el único que tiene, manda a Personas en vez de dejarla sin ninguno', async () => {
    admin.listUsers.mockResolvedValue([GENTE[0]!, user('ana', 'Ana', ['cocina'])])
    const el = await mount()
    expect(boton(el, 'Quitar a Ana')).toBeUndefined()
    expect(el.querySelector('.detalle a[href="/personas"]')).not.toBeNull()
  })

  it('a quien está desactivada no la cuenta en la lista, y en la ficha lo dice', async () => {
    admin.listUsers.mockResolvedValue([GENTE[0]!, user('ana', 'Ana', ['jota', 'cocina'], { is_active: false })])
    const el = await mount()
    expect(texto(el.querySelector('.lista section'))).toBe('ComunesCocinaLo usan Yo y la casa')
    expect(texto(el.querySelector('.detalle'))).toContain('Ana · cuenta desactivada')
  })

  it('no ofrece tocar a quien puede más', async () => {
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', null, { role: 'admin' }), user('jefe', 'Jefe', null, { role: 'owner' })])
    const el = await mount('admin')
    expect(texto(el.querySelector('.detalle'))).toContain('Jefe')
    expect(id(el, 'anadir')).toBeNull()
  })
})

describe('Agentes: crear', () => {
  it('uno para una persona dice lo que deja de usar, propone su nombre y abre su ficha', async () => {
    admin.createOwnAgent.mockResolvedValue(user('leo', 'Leo', ['leo'], { own_agent: { id: 'leo', state: 'pending', reason: null, model: null } }))
    const el = await mount()
    await pulsar(el, 'Crear un agente')
    expect([...id(el, 'persona').options].map((o) => o.value)).toEqual(['', 'ana', 'leo'])
    const zona = el.querySelector('.detalle [data-zona=pierde]')!
    expect(texto(zona)).toBe('')
    await poner(id(el, 'persona'), 'leo')
    expect(el.querySelector('.detalle [data-zona=pierde]')).toBe(zona)
    expect(texto(zona)).toContain('Leo dejará de usar «Jota»')
    expect(campo(el, 'Nombre').value).toBe('Leo')
    admin.listAgents.mockResolvedValue([COCINA, JOAN, agente('leo', { name: 'Leo', kind: 'own', user_id: 'leo', state: 'pending' })])
    await pulsar(el, 'Crear')
    expect(admin.createOwnAgent).toHaveBeenCalledWith('leo', { name: 'Leo', tools: ['web', 'home', 'tv', 'reminders'] })
    expect(titulo(el)).toBe('Leo')
  })

  it('los comunes que ya usaba no se pierden, y no se dice que sí', async () => {
    admin.listUsers.mockResolvedValue([GENTE[0]!, user('ana', 'Ana', ['cocina'])])
    const el = await mount()
    await pulsar(el, 'Crear un agente')
    await poner(id(el, 'persona'), 'ana')
    expect(texto(el.querySelector('.detalle'))).not.toContain('dejará de usar')
  })

  it('uno común saca su nombre de OpenClaw del que se le pone; si está cogido, pide otro', async () => {
    const el = await mount()
    await pulsar(el, 'Crear un agente')
    radio(el, 'Común').click()
    await flush()
    await poner(campo(el, 'Nombre'), 'Salón y Niños')
    admin.createAgent.mockRejectedValueOnce(new ApiError('conflict', 409, 'agent_name_taken'))
    await pulsar(el, 'Crear')
    expect(admin.createAgent).toHaveBeenCalledWith({ id: 'salon-y-ninos', name: 'Salón y Niños', tools: ['web', 'home', 'tv', 'reminders'] })
    expect(toast).toHaveBeenCalledWith('bad', expect.any(String), expect.stringContaining('Ya hay un agente con ese nombre'))
    const otro = campo(el, 'Nombre en OpenClaw')
    expect(document.activeElement).toBe(otro)
    expect(otro.getAttribute('aria-invalid')).toBe('true')
    expect(texto(otro.parentElement)).toContain('ya está cogido en OpenClaw')
    await poner(otro, 'salon2')
    expect(otro.getAttribute('aria-invalid')).toBeNull()
    admin.createAgent.mockResolvedValueOnce({ id: 'salon2', state: 'pending', reason: null })
    await pulsar(el, 'Crear')
    expect(admin.createAgent).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'salon2' }))
  })

  it('al descartarlo el foco va a la ficha que queda; al volver en el móvil, a la entrada elegida', async () => {
    const el = await mount()
    await pulsar(el, 'Crear un agente')
    boton(el, 'Descartar').focus()
    await pulsar(el, 'Descartar')
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
    boton(el, '‹ Agentes').focus()
    await pulsar(el, '‹ Agentes')
    expect(document.activeElement).toBe(el.querySelector('.lista [aria-current=true]'))
    await pulsar(el, 'Crear un agente')
    boton(el, '‹ Agentes').focus()
    await pulsar(el, '‹ Agentes')
    expect(document.activeElement).toBe(boton(el, 'Crear un agente'))
  })

  it('quien tiene los agentes limitados no crea comunes', async () => {
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', ['jota'], { role: 'admin' }), user('leo', 'Leo', ['jota'])])
    const el = await mount('admin')
    await pulsar(el, 'Crear un agente')
    expect(radio(el, 'Común').disabled).toBe(true)
  })
})

describe('Agentes: eliminar', () => {
  const luego = (dias: number) => new Date(Date.now() + dias * 86_400_000).toISOString()
  const fuera = (a: AgentRow, x: Partial<AgentRow> = {}): AgentRow => ({ ...a, state: 'pending', reason: 'removed', left_at: luego(-27), purge_at: luego(3), ...x })
  const aceptar = async (el: Element) => {
    el.querySelector<HTMLButtonElement>('[data-testid=aceptar]')!.click()
    await flush()
  }

  it('uno común dice a cuántos afecta; luego sale en «Eliminados» y se recupera', async () => {
    const el = await mount()
    expect(texto(el.querySelector('.lista'))).not.toContain('Eliminados')
    await pulsar(el, 'Eliminar agente')
    expect(texto(el.querySelector('[role=alertdialog]'))).toContain('Lo usan 2 personas y los aparatos de la casa.')
    admin.listAgents.mockResolvedValue([fuera(COCINA), JOAN, JOTA])
    await aceptar(el)
    expect(admin.deleteAgent).toHaveBeenCalledWith('cocina')
    expect(texto([...el.querySelectorAll('.lista section')].at(-1)!)).toBe('EliminadosCocinaSe borra en 3 días')
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
    admin.listAgents.mockResolvedValue([COCINA, JOAN, JOTA])
    await pulsar(el, 'Recuperar')
    expect(admin.recoverAgent).toHaveBeenCalledWith('cocina')
    expect(boton(el, 'Eliminar agente')).toBeDefined()
  })

  it('el de una persona dice que ella sigue; sin gestionar y huérfanos no se eliminan aquí', async () => {
    admin.listAgents.mockResolvedValue([JOAN, JOTA, agente('eva', { kind: 'own', household: false })])
    const el = await mount()
    await abrir(el, 'Joan')
    await pulsar(el, 'Eliminar agente')
    expect(texto(el.querySelector('[role=alertdialog]'))).toContain('Joan sigue en Fogar')
    await pulsar(el, 'Cancelar')
    for (const otro of ['Jota', 'eva']) {
      await abrir(el, otro)
      expect(boton(el, 'Eliminar agente')).toBeUndefined()
    }
  })

  it('si no se puede, el botón se apaga y dice qué hacer antes', async () => {
    admin.listAgents.mockResolvedValue([{ ...COCINA, stays: { reason: 'agent_only_of_person', name: 'Eva' } }])
    const el = await mount()
    expect(boton(el, 'Eliminar agente').disabled).toBe(true)
    expect(texto(el.querySelector('.eliminar'))).toContain('Es el único que tiene Eva. Dale otro antes en Personas.')
  })

  it('quien no puede usarlos todos no elimina uno común, ni nadie el suyo', async () => {
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', ['cocina', 'mio'], { role: 'admin' })])
    admin.listAgents.mockResolvedValue([COCINA, agente('mio', { kind: 'own', user_id: 'yo' })])
    const el = await mount('admin')
    expect(boton(el, 'Eliminar agente')).toBeUndefined()
    await abrir(el, 'mio')
    expect(boton(el, 'Eliminar agente')).toBeUndefined()
  })

  it('el que se fue con su persona no se recupera desde aquí', async () => {
    admin.listUsers.mockResolvedValue([GENTE[0]!, { ...GENTE[2]!, is_active: false, purge_at: luego(3) }])
    admin.listAgents.mockResolvedValue([COCINA, fuera(JOAN, { with_person: true })])
    const el = await mount()
    expect(texto(el.querySelector('.detalle'))).not.toContain('Joan') // ni en «Quién lo usa»
    await abrir(el, 'Joan')
    expect(boton(el, 'Recuperar')).toBeUndefined()
    expect(texto(el.querySelector('.detalle'))).toContain('Se fue con Joan')
  })

  it('al recuperarlo, dice si mientras tanto le dieron uno con terminal', async () => {
    admin.recoverAgent.mockRejectedValueOnce(new ApiError('invalid', 422, 'own_agent_only'))
    admin.listUsers.mockResolvedValue([GENTE[0]!, user('joan', 'Joan', ['jota'])])
    admin.listAgents.mockResolvedValue([COCINA, fuera(JOAN)])
    const el = await mount()
    await abrir(el, 'Joan')
    boton(el, 'Recuperar').focus()
    await pulsar(el, 'Recuperar')
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido hacerlo', expect.stringContaining('Mientras tanto le han dado'))
    expect(document.activeElement).toBe(boton(el, 'Recuperar'))
  })

  it('no ofrece recuperarlo si su persona está de baja o ya tiene otro propio, y dice qué hacer', async () => {
    const viejo = fuera(agente('viejo', { name: 'Viejo', kind: 'own', user_id: 'joan', household: false }))
    admin.listAgents.mockResolvedValue([COCINA, JOAN, viejo])
    let el = await mount()
    await abrir(el, 'Viejo')
    expect(boton(el, 'Recuperar')).toBeUndefined()
    expect(texto(el.querySelector('.detalle'))).toContain('Joan ya tiene otro agente propio')
    expect(texto(el.querySelector('.detalle'))).toContain('Era de Joan')
    quitar?.()
    admin.listUsers.mockResolvedValue([GENTE[0]!, { ...GENTE[2]!, is_active: false, purge_at: luego(3) }])
    el = await mount()
    await abrir(el, 'Viejo')
    expect(boton(el, 'Recuperar')).toBeUndefined()
    expect(texto(el.querySelector('.detalle'))).toContain('recupera antes a Joan en Personas')
  })

  it('mientras se elimina, su botón está ocupado y el foco queda en el nombre', async () => {
    let acabar = () => {}
    admin.deleteAgent.mockReturnValueOnce(new Promise<void>((r) => (acabar = r)))
    const el = await mount()
    boton(el, 'Eliminar agente').focus()
    await pulsar(el, 'Eliminar agente')
    await aceptar(el)
    expect(boton(el, 'Eliminar agente').getAttribute('aria-busy')).toBe('true')
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
    acabar()
    await flush()
  })

  it('uno eliminado no cuenta como otro con el que hablar', async () => {
    admin.listUsers.mockResolvedValue([GENTE[0]!, user('ana', 'Ana', ['cocina', 'viajes'])])
    admin.listAgents.mockResolvedValue([COCINA, fuera(agente('viajes'))])
    const el = await mount()
    expect(boton(el, 'Quitar a Ana')).toBeUndefined()
    expect(texto(el.querySelector('.detalle'))).toContain('es el único que tiene')
  })

  it('mientras se quita de OpenClaw se mira cada poco; quitado, ya no', async () => {
    vi.useFakeTimers()
    admin.listAgents.mockResolvedValue([COCINA, fuera(JOAN, { reason: 'removing' })])
    await mount()
    admin.listAgents.mockResolvedValue([COCINA, fuera(JOAN)])
    await vi.advanceTimersByTimeAsync(2000)
    const veces = admin.listAgents.mock.calls.length
    expect(veces).toBe(2)
    await vi.advanceTimersByTimeAsync(6000)
    expect(admin.listAgents.mock.calls.length).toBe(veces)
  })
})
