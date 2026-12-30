import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { AgentRow, ClientResponse, Home, RolePermission, RoleRow, UserRole, UserRow } from '@/api/types'
import { toast } from '@/lib/toasts'
import { type Permission, useSessionStore } from '@/stores/session'
import PersonasView from './PersonasView.vue'

vi.mock('@/api/admin', () => ({
  createUser: vi.fn(),
  deleteUser: vi.fn(),
  recoverUser: vi.fn(),
  recoverAgent: vi.fn(),
  retryManagedAgent: vi.fn(),
  updateUser: vi.fn(),
  listUsers: vi.fn(),
  listRoles: vi.fn(),
  createRole: vi.fn(),
  updateRole: vi.fn(),
  deleteRole: vi.fn(),
  getHome: vi.fn(),
  updateHome: vi.fn(),
  listClients: vi.fn(),
  deleteClient: vi.fn(),
  getConversationAgents: vi.fn(),
  getAgentsExecution: vi.fn(),
  getAgentModels: vi.fn(),
  listAgents: vi.fn(),
  retryAgent: vi.fn(),
}))
vi.mock('@/api/haControl', () => ({
  getRules: vi.fn(async () => []),
  getHouse: vi.fn(async () => ({ areas: [], devices: [], entities: [] })),
  getReach: vi.fn(async () => ({ can: [], cannot: [], restricted: false, speaks: true })),
  createRule: vi.fn(),
  deleteRule: vi.fn(),
}))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const admin = vi.mocked(await import('@/api/admin'))
const ha = vi.mocked(await import('@/api/haControl'))

const p = (id: Permission, label: string, requires: Permission | null = null): RolePermission => ({ id, label, requires, group: 'Todo', hint: '' })
const PERMISOS = [
  p('house.view', 'Ver la casa'),
  p('house.control', 'Controlar la casa', 'house.view'),
  p('chat', 'Hablar con Fogar'),
  p('people', 'Añadir y cambiar personas'),
  p('roles', 'Crear y asignar roles', 'people'),
  p('devices', 'Emparejar y quitar aparatos'),
  p('settings', 'Cambiar ajustes'),
]
const TODO = PERMISOS.map((x) => x.id)
const role = (id: string, name: string, permissions: Permission[], builtin = true): RoleRow => ({ id, name, permissions, builtin, adjusted: false, people: 0 })
const ROLES = [
  role('owner', 'Dueño', TODO),
  role('admin', 'Administrador', TODO),
  role('member', 'Miembro', ['house.view', 'house.control', 'chat']),
  role('r1', 'Equipo', ['chat'], false),
]
const user = (id: string, name: string, extra: Partial<UserRow> = {}): UserRow => ({
  id,
  username: id,
  display_name: name,
  role: 'member',
  role_id: null,
  agent: null,
  allowed_agents: null,
  is_active: true,
  created_at: '2026-11-20T10:00:00Z',
  effective_agent: 'main',
  agent_shared: false,
  ...extra,
})
const client = (id: string, name: string, extra: Partial<ClientResponse> = {}) => ({ id, name, is_active: true, user_id: null, ...extra }) as ClientResponse
const home = (notify: string | null): Home => ({ id: 'h', name: 'Casa', agent: null, notify_client_id: notify })
const flush = async () => {
  for (let i = 0; i < 12; i++) await nextTick()
}

let quitar: (() => void) | null = null
async function mount(rol: UserRole = 'owner', permisos: Permission[] = TODO, gente?: UserRow[]) {
  if (gente) admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role: rol }), ...gente])
  const el = document.createElement('div')
  document.body.append(el)
  const pinia = createPinia()
  setActivePinia(pinia)
  useSessionStore().signIn('tok', 'este', { id: 'yo', username: 'yo', display_name: 'Yo', role: rol }, false, permisos)
  const app = createApp(PersonasView).use(pinia)
  app.mount(el)
  quitar = () => (app.unmount(), el.remove())
  await flush()
  return el
}

const boton = (el: Element, texto: string) =>
  [...el.querySelectorAll('button')].find((b) => b.textContent?.trim() === texto) as HTMLButtonElement
const pulsar = async (el: Element, texto: string) => {
  boton(el, texto).click()
  await flush()
}
const abrir = async (el: Element, nombre: string) => {
  ;([...el.querySelectorAll('.lista button')].find((b) => b.textContent?.trim().startsWith(nombre)) as HTMLButtonElement).click()
  await flush()
}
const campo = (el: Element, etiqueta: string) =>
  [...el.querySelectorAll('label')].find((l) => l.textContent?.trim().startsWith(etiqueta))?.parentElement?.querySelector('input') as HTMLInputElement
const escribir = async (input: HTMLInputElement, valor: string) => {
  input.value = valor
  input.dispatchEvent(new Event('input'))
  await flush()
}
const opcion = (el: Element, texto: string) =>
  [...el.querySelectorAll('label.opcion')].find((l) => l.textContent?.trim() === texto)?.querySelector('input') as HTMLInputElement
const marcar = async (input: HTMLInputElement) => {
  input.checked = input.type === 'radio' ? true : !input.checked
  input.dispatchEvent(new Event('change'))
  await flush()
}
const elegir = async (select: HTMLSelectElement, valor: string) => {
  select.value = valor
  select.dispatchEvent(new Event('change'))
  await flush()
}
const rolDe = (el: Element) => el.querySelector<HTMLSelectElement>('[data-testid=rol]')!
const permiso = (el: Element, id: Permission) => el.querySelector<HTMLInputElement>(`[data-permiso="${id}"]`)!
const titulo = (el: Element) => el.querySelector('.detalle h2')?.textContent
const guardar = (el: Element) => el.querySelector('.guardar')

beforeEach(() => {
  vi.clearAllMocks()
  admin.getHome.mockResolvedValue(home(null))
  admin.getConversationAgents.mockResolvedValue({ agents: ['casa', 'joan'], default: 'casa' })
  admin.getAgentsExecution.mockResolvedValue([])
  admin.getAgentModels.mockResolvedValue({ default: 'uno', models: ['uno', 'dos'] })
  admin.listRoles.mockResolvedValue({ permissions: PERMISOS, roles: ROLES })
  admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role: 'owner' }), user('u1', 'Ana'), user('u2', 'Luis', { is_active: false })])
  admin.listClients.mockResolvedValue([
    client('tv', 'Tele'),
    client('off', 'Altavoz', { is_active: false }),
    client('m1', 'Móvil', { user_id: 'u1' }),
    client('m2', 'Tablet', { user_id: 'u2' }),
    client('mudo', 'Radio', { push_enabled: false }),
    client('pantalla', 'Pantalla', { output_mode: ['text'] }),
  ])
})
afterEach(() => {
  quitar?.()
  quitar = null
})

describe('Personas: avisos del hogar', () => {
  const avisos = (el: Element) =>
    [...el.querySelectorAll('label')].find((l) => l.textContent?.includes('Avisos del hogar en…'))?.querySelector('select') as HTMLSelectElement

  it('ofrece los aparatos activos, avisa si no hay ninguno elegido y guarda al elegir', async () => {
    admin.updateHome.mockResolvedValue(home('tv'))
    const el = await mount()
    expect([...avisos(el).options].map((o) => o.textContent)).toEqual(['Ninguno', 'Tele', 'Móvil · de Ana', 'Pantalla (solo texto, no suena)'])
    expect(el.textContent).toContain('Elige dónde suenan los avisos')
    await elegir(avisos(el), 'tv')
    expect(admin.updateHome).toHaveBeenCalledWith({ notify_client_id: 'tv' })
    expect(el.textContent).not.toContain('Elige dónde suenan los avisos')
  })

  it('si no puede leer los aparatos, Personas sigue; sin permiso de ajustes no se enseñan', async () => {
    admin.listClients.mockRejectedValue(new Error('caído'))
    const el = await mount()
    expect(el.textContent).toContain('Ana')
    expect(el.textContent).toContain('No pude leer los aparatos del hogar')
    quitar!()
    expect((await mount('member', ['people'])).textContent).not.toContain('No pude leer los aparatos del hogar')
  })
})

describe('Personas: cada persona', () => {
  it('dice dónde ejecuta el agente que la atiende; si no se sabe, no lo inventa', async () => {
    admin.getAgentsExecution.mockResolvedValue([{ agent: 'main', terminal: 'server', files: 'server' }])
    const gente = [user('u1', 'Ana'), user('u2', 'Luis', { effective_agent: 'otro' })]
    const el = await mount('owner', TODO, gente)
    await abrir(el, 'Ana')
    expect(el.querySelector('[data-testid=ejecucion]')?.textContent).toBe('Dónde ejecuta «main»: en el servidor, sin caja')
    await abrir(el, 'Luis')
    expect(el.querySelector('[data-testid=ejecucion]')).toBeNull()
  })

  it('están bajo su rol, también quien tiene uno propio', async () => {
    const el = await mount('owner', TODO, [user('u1', 'Ana'), user('u2', 'Joan', { role_id: 'r1', allowed_agents: ['joan'] })])
    const grupos = [...el.querySelectorAll('.lista section')].map((s) => s.textContent?.replace(/\s+/g, ' ').trim())
    expect(grupos[2]).toContain('Miembro')
    expect(grupos[2]).toContain('Ana')
    expect(grupos[3]).toMatch(/Equipo.*Joan.*joan/)
    expect(grupos[1]).toContain('Nadie todavía')
  })

  it('cambiar el rol dice qué gana y qué pierde, y manda solo eso', async () => {
    admin.updateUser.mockResolvedValue(user('u1', 'Ana'))
    const el = await mount()
    await abrir(el, 'Ana')
    expect(guardar(el)).toBeNull()
    await elegir(rolDe(el), 'r1')
    expect(guardar(el)?.textContent).toContain('Ana pasa a «Equipo». Pierde: ver la casa y controlar la casa.')
    await pulsar(el, 'Guardar')
    expect(admin.updateUser).toHaveBeenCalledWith('u1', { role: 'member', role_id: 'r1' })
    quitar!()
    const otra = await mount('owner', TODO, [user('u1', 'Ana', { role_id: 'r1' })])
    await abrir(otra, 'Ana')
    await elegir(rolDe(otra), 'member')
    await pulsar(otra, 'Guardar')
    expect(admin.updateUser).toHaveBeenLastCalledWith('u1', { role: 'member', role_id: null })
  })

  it('un cambio de otro con la ficha abierta no se pisa: se manda solo lo que cambié yo', async () => {
    admin.updateUser.mockResolvedValue(user('u1', 'Ana'))
    const el = await mount()
    await abrir(el, 'Ana')
    await escribir(campo(el, 'Nombre'), 'Ana María')
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role: 'owner' }), user('u1', 'Ana', { role_id: 'r1', is_active: false })])
    await pulsar(el, 'Desactivar')
    expect(admin.updateUser).toHaveBeenLastCalledWith('u1', { is_active: false })
    await pulsar(el, 'Guardar')
    expect(admin.updateUser).toHaveBeenLastCalledWith('u1', { display_name: 'Ana María' })
  })

  it('al editar agentes conserva los que ya tenía aunque hoy no estén, y quien la atiende es uno marcado', async () => {
    admin.updateUser.mockResolvedValue(user('u1', 'Ana'))
    const el = await mount('owner', TODO, [user('u1', 'Ana', { allowed_agents: ['viejo', 'casa'], agent: 'casa' })])
    await abrir(el, 'Ana')
    expect(opcion(el, 'viejo').checked).toBe(true)
    await marcar(opcion(el, 'casa'))
    await pulsar(el, 'Guardar')
    expect(admin.updateUser).toHaveBeenCalledWith('u1', { allowed_agents: ['viejo'], agent: 'viejo' })
  })

  it('bajar a un dueño pide sus agentes y lo guarda todo junto; descartar no cambia nada', async () => {
    admin.updateUser.mockResolvedValue(user('u1', 'Ana'))
    const el = await mount('owner', TODO, [user('u1', 'Ana', { role: 'owner' })])
    await abrir(el, 'Ana')
    await elegir(rolDe(el), 'member')
    expect(guardar(el)?.textContent).toContain('Falta elegir qué agentes puede usar.')
    expect(boton(el, 'Guardar').disabled).toBe(true)
    await pulsar(el, 'Descartar')
    expect(rolDe(el).value).toBe('owner')
    await elegir(rolDe(el), 'member')
    await marcar(opcion(el, 'Solo estos'))
    await marcar(opcion(el, 'joan'))
    await pulsar(el, 'Guardar')
    expect(admin.updateUser).toHaveBeenCalledWith('u1', { role: 'member', role_id: null, allowed_agents: ['joan'], agent: 'joan' })
  })

  it('el alta dice qué falta, obliga a elegir agentes y crea con el rol elegido', async () => {
    admin.createUser.mockResolvedValue(user('u3', 'Joan'))
    const el = await mount('owner', [...TODO, 'agents'])
    await pulsar(el, 'Añadir una persona')
    expect(boton(el, 'Añadir').disabled).toBe(true)
    await escribir(campo(el, 'Nombre'), 'Joan')
    await escribir(campo(el, 'Usuario'), 'joan')
    await escribir(campo(el, 'Contraseña'), 'contraseña larga')
    await marcar(opcion(el, 'Elegir entre los que hay'))
    expect(guardar(el)?.textContent).toContain('Falta elegir qué agentes puede usar.')
    await marcar(opcion(el, 'Todos'))
    await elegir(rolDe(el), 'r1')
    expect(guardar(el)?.textContent).toContain('Joan entrará como «Equipo»')
    await pulsar(el, 'Añadir')
    expect(admin.createUser).toHaveBeenCalledWith({
      username: 'joan', display_name: 'Joan', password: 'contraseña larga', role: 'member', role_id: 'r1', allowed_agents: null,
    })
  })

  it('sin la lista de agentes no se puede limitar a nadie', async () => {
    admin.getConversationAgents.mockRejectedValue(new Error('caído'))
    const el = await mount('owner', [...TODO, 'agents'])
    await pulsar(el, 'Añadir una persona')
    await marcar(opcion(el, 'Elegir entre los que hay'))
    expect(opcion(el, 'Solo estos').disabled).toBe(true)
    expect(el.textContent).toContain('No pude leer los agentes de OpenClaw')
  })

  it('contraseña y aparatos', async () => {
    const el = await mount()
    await abrir(el, 'Ana')
    // La de otra persona no la pone nadie: solo se dice cómo se recupera, en la máquina.
    expect(boton(el, 'Cambiar contraseña')).toBeUndefined()
    expect(el.querySelector('[data-testid=su-clave]')?.textContent).toContain('fogar-gw users reset-password u1')
    await abrir(el, 'Yo')
    expect(el.querySelector('[data-testid=su-clave]')?.textContent).toContain('Mis dispositivos')
    await abrir(el, 'Ana')
    await pulsar(el, 'Quitar')
    expect(admin.deleteClient).not.toHaveBeenCalled()
    el.querySelector<HTMLButtonElement>('[data-testid=aceptar]')!.click()
    await flush()
    expect(admin.deleteClient).toHaveBeenCalledWith('m1')
  })

  it('un administrador no cambia a quien puede más; a otro administrador no lo baja, y a sí mismo tampoco', async () => {
    admin.listUsers.mockResolvedValue([
      user('yo', 'Yo', { role: 'admin', allowed_agents: ['casa'] }),
      user('u1', 'Ana'),
      user('u2', 'Luis', { allowed_agents: ['casa'] }),
      user('u3', 'Joan', { role: 'admin', allowed_agents: ['casa'] }),
    ])
    const el = await mount('admin')
    expect(rolDe(el)).toBeNull() // el suyo
    expect(boton(el, 'Borrar')).toBeUndefined()
    await abrir(el, 'Ana')
    expect(el.textContent).toContain('Puede más que tú')
    expect(boton(el, 'Cambiar contraseña')).toBeUndefined()
    await abrir(el, 'Luis')
    expect([...rolDe(el).options].map((o) => o.value)).toEqual(['admin', 'member', 'r1'])
    await abrir(el, 'Joan')
    expect(rolDe(el)).toBeNull()
    expect(boton(el, 'Borrar')).toBeUndefined()
    expect(boton(el, 'Cambiar contraseña')).toBeUndefined()
  })

  it('quien no puede con roles añade miembros y no los toca', async () => {
    const el = await mount('member', ['house.view', 'house.control', 'chat', 'people'], [user('u1', 'Ana')])
    expect(boton(el, 'Crear un rol')).toBeUndefined()
    await pulsar(el, 'Añadir una persona')
    expect(rolDe(el)).toBeNull()
    await abrir(el, 'Miembro')
    expect(permiso(el, 'chat').disabled).toBe(true)
    expect(boton(el, 'Hacer una copia')).toBeUndefined()
  })
})

describe('Personas: el mando de la tele', () => {
  it('con una tele en casa, desactivar o dar de baja a alguien avisa de que su mando sigue valiendo', async () => {
    admin.listClients.mockResolvedValue([client('tv', 'Tele', { client_type: 'screen' }), client('m1', 'Móvil', { user_id: 'u1' })])
    admin.updateUser.mockResolvedValue(user('u1', 'Ana', { is_active: false }))
    const el = await mount()
    await abrir(el, 'Ana')
    await pulsar(el, 'Desactivar')
    expect(toast).toHaveBeenCalledWith('warn', 'Su mando de la tele sigue valiendo', expect.stringContaining('quítalo desde la tele'))
    await pulsar(el, 'Dar de baja')
    expect(document.body.textContent).toContain('quítalo desde la tele')
  })

  it('sin tele no dice nada del mando', async () => {
    admin.listClients.mockResolvedValue([client('m1', 'Móvil', { user_id: 'u1', client_type: 'screen' })])
    admin.updateUser.mockResolvedValue(user('u1', 'Ana', { is_active: false }))
    const el = await mount()
    await abrir(el, 'Ana')
    await pulsar(el, 'Desactivar')
    expect(toast).not.toHaveBeenCalledWith('warn', expect.anything(), expect.anything())
    await pulsar(el, 'Dar de baja')
    expect(document.body.textContent).not.toContain('quítalo desde la tele')
  })
})

describe('Personas: los roles', () => {
  it('el de dueño no se cambia; los demás dicen a quién afecta', async () => {
    admin.updateRole.mockResolvedValue(ROLES[2]!)
    const el = await mount()
    await abrir(el, 'Dueño')
    expect(TODO.every((x) => permiso(el, x).disabled)).toBe(true)
    await abrir(el, 'Miembro')
    await marcar(permiso(el, 'house.view')) // se lleva el que lo necesita
    expect(permiso(el, 'house.control').checked).toBe(false)
    expect(permiso(el, 'house.control').disabled).toBe(true)
    expect(guardar(el)?.textContent).toContain('Afecta a Ana y Luis. Pierde: ver la casa y controlar la casa.')
    await pulsar(el, 'Guardar')
    expect(admin.updateRole).toHaveBeenCalledWith('member', { permissions: ['chat'] })
  })

  it('crear uno desde una copia', async () => {
    admin.createRole.mockResolvedValue(role('r2', 'Obra', ['chat', 'people'], false))
    const el = await mount()
    await abrir(el, 'Equipo')
    await pulsar(el, 'Hacer una copia')
    await escribir(campo(el, 'Nombre del rol'), 'Obra')
    await marcar(permiso(el, 'people'))
    await pulsar(el, 'Crear rol')
    expect(admin.createRole).toHaveBeenCalledWith({ name: 'Obra', permissions: ['chat', 'people'] })
  })

  it('pasar a alguien a un rol abre su ficha con el rol puesto, sin guardar', async () => {
    const el = await mount()
    await abrir(el, 'Equipo')
    await elegir(el.querySelector('[data-testid=pasar]')!, 'u1')
    expect(titulo(el)).toBe('Ana')
    expect(rolDe(el).value).toBe('r1')
    expect(guardar(el)?.textContent).toContain('Ana pasa a «Equipo»')
    expect(admin.updateUser).not.toHaveBeenCalled()
  })

  it('borrar uno propio solo sin gente; a uno de serie ajustado, dejarlo como venía', async () => {
    admin.listRoles.mockResolvedValue({ permissions: PERMISOS, roles: ROLES.map((r) => (r.id === 'member' ? { ...r, adjusted: true } : r)) })
    const el = await mount('owner', TODO, [user('u1', 'Ana', { role_id: 'r1' })])
    await abrir(el, 'Equipo')
    expect(boton(el, 'Borrar rol').disabled).toBe(true)
    expect(el.textContent).toContain('pasa antes a Ana a otro rol')
    await abrir(el, 'Miembro')
    await pulsar(el, 'Volver a como venía')
    await pulsar(el, 'Dejarlo como venía')
    expect(admin.deleteRole).toHaveBeenCalledWith('member')
  })

  it('no se da lo que no se tiene, y el rol de uno lo cambia otro', async () => {
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role_id: 'r1' })])
    const el = await mount('member', ['chat', 'people', 'roles'])
    await abrir(el, 'Equipo')
    expect(el.textContent).toContain('Es el tuyo: lo cambia otra persona.')
    expect(permiso(el, 'chat').disabled).toBe(true)
    await pulsar(el, 'Crear un rol')
    expect(permiso(el, 'chat').disabled).toBe(false)
    expect(permiso(el, 'settings').disabled).toBe(true)
    expect(el.textContent).toContain('Tú no lo tienes')
  })

  it('cambios sin guardar: pregunta antes de irse', async () => {
    const pregunta = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const el = await mount()
    await abrir(el, 'Miembro')
    await marcar(permiso(el, 'people'))
    await abrir(el, 'Ana')
    expect(titulo(el)).toBe('Miembro')
    pregunta.mockReturnValue(true)
    await abrir(el, 'Ana')
    expect(titulo(el)).toBe('Ana')
    pregunta.mockRestore()
  })

  it('un error dice por qué y deja lo que había', async () => {
    admin.updateRole.mockRejectedValue(new ApiError('conflict', 409, 'role_name_taken'))
    const el = await mount()
    await abrir(el, 'Equipo')
    await escribir(campo(el, 'Nombre del rol'), 'Miembro')
    await pulsar(el, 'Guardar')
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido hacerlo', 'Ya hay un rol con ese nombre.')
    expect(campo(el, 'Nombre del rol').value).toBe('Miembro')
  })
})

describe('Personas: el agente propio', () => {
  const con = (state: 'pending' | 'ready', reason: string | null = null) =>
    user('u1', 'Joan', { agent: 'joan', allowed_agents: ['joan'], own_agent: { id: 'joan', state, reason, model: null } })
  const suyo = (el: Element) => el.querySelector('[data-testid=agente-propio]')!

  it('sin «Crear, cambiar y eliminar agentes» no se ofrece: se elige entre los que hay', async () => {
    const el = await mount()
    await pulsar(el, 'Añadir una persona')
    expect(el.textContent).not.toContain('Uno propio, sin terminal')
    expect(el.querySelector('[data-testid=modelo]')).toBeNull()
  })

  it('es lo que se ofrece al dar de alta; si el nombre ya existe, pide otro', async () => {
    admin.createUser.mockRejectedValueOnce(new ApiError('conflict', 409, 'agent_name_taken'))
    const el = await mount('owner', [...TODO, 'agents'])
    await pulsar(el, 'Añadir una persona')
    await escribir(campo(el, 'Nombre'), 'Joan')
    await escribir(campo(el, 'Usuario'), 'joan')
    await escribir(campo(el, 'Contraseña'), 'contraseña larga')
    await elegir(el.querySelector('[data-testid=modelo]')!, 'dos')
    expect(campo(el, 'Nombre de su agente')).toBeUndefined()
    await pulsar(el, 'Añadir')
    const alta = { username: 'joan', password: 'contraseña larga', display_name: 'Joan', role: 'member', role_id: null }
    expect(admin.createUser).toHaveBeenLastCalledWith({ ...alta, own_agent: { model: 'dos' } })
    expect(guardar(el)?.textContent).toContain('Falta otro nombre para su agente.')
    admin.createUser.mockResolvedValue(con('pending'))
    await escribir(campo(el, 'Nombre de su agente'), 'casa-joan')
    await pulsar(el, 'Añadir')
    expect(admin.createUser).toHaveBeenLastCalledWith({ ...alta, own_agent: { id: 'casa-joan', model: 'dos' } })
  })

  it('mientras se prepara, se mira solo hasta que está listo', async () => {
    vi.useFakeTimers()
    try {
      const el = await mount('owner', TODO, [con('pending')])
      await abrir(el, 'Joan')
      expect(suyo(el).textContent).toContain('Preparando…')
      expect(el.textContent).not.toContain('Agentes que puede usar')
      admin.listUsers.mockResolvedValue([con('ready')])
      await vi.advanceTimersByTimeAsync(2000)
      await flush()
      expect(suyo(el).textContent).toContain('Listo')
      const veces = admin.listUsers.mock.calls.length
      await vi.advanceTimersByTimeAsync(6000)
      expect(admin.listUsers.mock.calls.length).toBe(veces)
    } finally {
      vi.useRealTimers()
    }
  })

  it('si alguien lo abrió lo dice, y solo se cierra al pedirlo', async () => {
    admin.retryAgent.mockResolvedValue(con('pending'))
    const el = await mount('owner', TODO, [con('pending', 'agent_changed')])
    expect(el.querySelector('.lista')?.textContent).toContain('Su agente necesita atención')
    await abrir(el, 'Joan')
    expect(suyo(el).textContent).toContain('o esta versión de Fogar pide un límite más')
    await pulsar(el, 'Volver a limitarlo')
    expect(admin.retryAgent).toHaveBeenCalledWith('u1')
  })
})

describe('las reglas de la casa', () => {
  it('salen en una persona y en un rol, no en un dueño, y no tocan lo que hay sin guardar', async () => {
    const el = await mount()
    expect(el.querySelector('[data-testid=reglas-casa]')).toBeNull()
    await abrir(el, 'Ana')
    expect(ha.getReach).toHaveBeenLastCalledWith({ user_id: 'u1' })
    await escribir(campo(el, 'Nombre'), 'Ana María')
    const s = el.querySelector<HTMLSelectElement>('select[aria-label="Qué parte de la casa"]')!
    await elegir(s, 'all')
    await pulsar(el, 'Añadir')
    el.querySelector<HTMLElement>('[role=alertdialog] [data-testid=aceptar]')!.click()
    await flush()
    expect(ha.createRule).toHaveBeenCalledWith({ user_id: 'u1', target: 'all', effect: 'deny' })
    expect(campo(el, 'Nombre').value).toBe('Ana María')
    expect(guardar(el)).not.toBeNull()
  })

  it('sin el permiso de roles no se piden', async () => {
    const el = await mount('admin', TODO.filter((x) => x !== 'roles'))
    await abrir(el, 'Ana')
    expect(el.querySelector('[data-testid=reglas-casa]')).toBeNull()
    expect(ha.getRules).not.toHaveBeenCalled()
  })
})

describe('Personas: los agentes por su nombre', () => {
  const fila = (id: string, name: string | null) => ({ id, name }) as AgentRow
  const ANA = user('u1', 'Ana', { allowed_agents: ['cocina-n', 'dev'], agent: 'cocina-n', effective_agent: 'cocina-n' })

  it('con permiso de agentes sale su nombre, con el id si dos se llaman igual', async () => {
    admin.listAgents.mockResolvedValue([fila('cocina-n', 'Chef'), fila('dev', 'Otro'), fila('dev2', 'Otro')])
    const el = await mount('owner', [...TODO, 'agents'], [ANA])
    expect(el.querySelector('.lista')?.textContent).toContain('Chef, Otro (dev)')
    await abrir(el, 'Ana')
    expect(el.querySelector('.detalle')?.textContent).toContain('la atiende «Chef»')
    expect(opcion(el, 'Chef')).toBeDefined()
  })

  it('sin permiso no se piden, y si fallan queda el id', async () => {
    admin.listAgents.mockClear()
    await mount('owner', TODO, [ANA])
    expect(admin.listAgents).not.toHaveBeenCalled()
    quitar?.()
    admin.listAgents.mockRejectedValue(new Error('caído'))
    const el = await mount('owner', [...TODO, 'agents'], [ANA])
    expect(el.querySelector('.lista')?.textContent).toContain('cocina-n, dev')
  })
})

it('si mientras se relee se abre otra persona, no devuelve a la guardada', async () => {
  const gente = [user('u1', 'Ana'), user('u2', 'Leo')]
  const el = await mount('owner', TODO, gente)
  await abrir(el, 'Ana')
  await escribir(campo(el, 'Nombre'), 'Anita')
  admin.updateUser.mockResolvedValue(gente[0]!)
  let soltar = (_: UserRow[]) => {}
  admin.listUsers.mockReturnValueOnce(new Promise((r) => (soltar = r)))
  await pulsar(el, 'Guardar')
  await abrir(el, 'Leo')
  soltar([user('yo', 'Yo', { role: 'owner' }), ...gente])
  await flush()
  expect(el.querySelector('.detalle h2')?.textContent).toBe('Leo')
})

describe('Personas: la baja', () => {
  const luego = (dias: number) => new Date(Date.now() + dias * 86_400_000).toISOString()
  const propio = (state: 'pending' | 'ready', reason: string | null) => ({ id: 'joan', state, reason, model: null })
  const joan = (x: Partial<UserRow> = {}) => user('joan', 'Joan', { allowed_agents: ['joan'], own_agent: propio('ready', null), ...x })
  const deBaja = (reason = 'removed', x: Partial<UserRow> = {}) =>
    joan({ is_active: false, left_at: luego(-27), purge_at: luego(3), private_conversations: 14, own_agent: propio('pending', reason), ...x })
  const dialogo = (el: Element) => el.querySelector('[role=alertdialog]')
  const aceptar = async (el: Element) => {
    el.querySelector<HTMLButtonElement>('[data-testid=aceptar]')!.click()
    await flush()
  }

  it('dice qué pasa, y al hacerlo enseña cómo recuperarla con el foco en su nombre', async () => {
    const el = await mount('owner', TODO, [joan()])
    await abrir(el, 'Joan')
    await pulsar(el, 'Dar de baja')
    expect(dialogo(el)?.textContent).toContain('¿Dar de baja a Joan?')
    expect(dialogo(el)?.textContent).toContain('su cuenta, su agente y sus conversaciones')
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role: 'owner' }), deBaja()])
    await aceptar(el)
    expect(admin.deleteUser).toHaveBeenCalledWith('joan')
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
    expect(boton(el, 'Recuperar a Joan')).toBeDefined()
  })

  it('sin agente propio no lo menciona; si falla, el foco vuelve al botón', async () => {
    admin.deleteUser.mockRejectedValueOnce(new ApiError('forbidden', 403, 'beyond_you'))
    const el = await mount('owner', TODO, [user('u1', 'Ana')])
    await abrir(el, 'Ana')
    boton(el, 'Dar de baja').focus()
    await pulsar(el, 'Dar de baja')
    expect(dialogo(el)?.textContent).toContain('su cuenta y sus conversaciones')
    await aceptar(el)
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido hacerlo', expect.any(String))
    expect(document.activeElement).toBe(boton(el, 'Dar de baja'))
  })

  it('sale solo en su grupo, con lo que se guarda, y se recupera', async () => {
    const el = await mount('owner', TODO, [deBaja()])
    const secciones = [...el.querySelectorAll('.lista section')]
    expect(secciones.filter((s) => s.textContent?.includes('Joan')).map((s) => s.textContent)).toEqual(['De bajaJoanSe borra en 3 días'])
    await abrir(el, 'Miembro')
    expect(el.querySelector('.detalle')?.textContent).not.toContain('Joan')
    await abrir(el, 'Joan')
    const ficha = el.querySelector('.detalle')!
    expect(ficha.textContent).toContain('Quitado de OpenClaw. Conserva su memoria y su carpeta')
    expect(ficha.textContent).toMatch(/De baja desde el \d+ de \S+ · Se borra en 3 días/)
    expect(ficha.textContent).toContain('14 conversaciones privadas')
    expect(ficha.querySelector('input, select')).toBeNull()
    admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role: 'owner' }), joan()])
    await pulsar(el, 'Recuperar a Joan')
    expect(admin.recoverUser).toHaveBeenCalledWith('joan')
    expect(boton(el, 'Dar de baja')).toBeDefined()
  })

  it('si recuperar falla, dice por qué y devuelve el foco', async () => {
    admin.recoverUser.mockRejectedValueOnce(new ApiError('conflict', 409, 'too_late'))
    const el = await mount('owner', TODO, [deBaja()])
    await abrir(el, 'Joan')
    boton(el, 'Recuperar a Joan').focus()
    await pulsar(el, 'Recuperar a Joan')
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido hacerlo', 'Ya ha pasado el plazo para recuperarlo.')
    expect(document.activeElement).toBe(boton(el, 'Recuperar a Joan'))
  })

  it('con su agente aún en OpenClaw lo dice; si allí hay otro, deja reintentar', async () => {
    let el = await mount('owner', TODO, [deBaja('removing')])
    await abrir(el, 'Joan')
    expect(el.querySelector('[data-zona=estado]')?.textContent).toContain('Fogar lo hará en cuanto vuelva')
    quitar?.()
    el = await mount('owner', [...TODO, 'agents'], [deBaja('workspace_changed')])
    await abrir(el, 'Joan')
    await pulsar(el, 'Reintentar')
    expect(admin.retryManagedAgent).toHaveBeenCalledWith('joan')
  })

  it('al acabar de quitarlo lo dice en el mismo sitio, una vez, y sin mover lo de abajo', async () => {
    vi.useFakeTimers()
    try {
      const el = await mount('owner', TODO, [deBaja('removing')])
      await abrir(el, 'Joan')
      const zona = el.querySelector('[data-zona=estado]')!
      const bloques = el.querySelector('.detalle .ficha')!.children.length
      admin.listUsers.mockResolvedValue([user('yo', 'Yo', { role: 'owner' }), deBaja('removed')])
      await vi.advanceTimersByTimeAsync(2000)
      await flush()
      expect(el.querySelector('[data-zona=estado]')).toBe(zona)
      expect(zona.textContent).toBe('Quitado de OpenClaw. Conserva su memoria y su carpeta')
      expect(el.querySelector('.detalle')!.textContent!.split('Quitado de OpenClaw')).toHaveLength(2)
      expect(el.querySelectorAll('.detalle [aria-live]')).toHaveLength(1)
      expect(el.querySelector('.detalle .ficha')!.children).toHaveLength(bloques)
      expect(el.querySelector('.hueco')?.textContent).toContain('Falta quitarlo de OpenClaw')
    } finally {
      vi.useRealTimers()
    }
  })

  it('con otro agente en su sitio no promete el suyo; con el borrado en marcha no dice que no existió', async () => {
    let el = await mount('owner', TODO, [deBaja('workspace_changed')])
    await abrir(el, 'Joan')
    let ficha = el.querySelector('.detalle')!.textContent!
    expect(ficha).toContain('Su agente no volverá a contestar hasta que quites el otro en OpenClaw.')
    for (const no of ['papelera', 'lo mismo que tenía']) expect(ficha).not.toContain(no)
    quitar?.()
    el = await mount('owner', TODO, [deBaja('erasing', { purge_at: luego(-0.01) })])
    await abrir(el, 'Joan')
    ficha = el.querySelector('.detalle')!.textContent!
    expect(ficha).toContain('papelera')
    expect(ficha).not.toContain('no llegó a crearlo')
    expect(boton(el, 'Recuperar a Joan')).toBeUndefined()
  })

  it('mientras se da de baja, solo su botón está ocupado y el foco queda en el nombre', async () => {
    let acabar = () => {}
    admin.deleteUser.mockReturnValueOnce(new Promise<void>((r) => (acabar = r)))
    const el = await mount('owner', TODO, [joan()])
    await abrir(el, 'Joan')
    boton(el, 'Dar de baja').focus()
    await pulsar(el, 'Dar de baja')
    await aceptar(el)
    expect(boton(el, 'Dar de baja').getAttribute('aria-busy')).toBe('true')
    expect(boton(el, 'Desactivar').getAttribute('aria-busy')).toBeNull()
    expect(boton(el, 'Desactivar').disabled).toBe(true)
    expect(document.activeElement).toBe(el.querySelector('.detalle h2'))
    acabar()
    await flush()
  })

  it('si su agente nunca llegó a existir, ni falta quitarlo ni guarda nada', async () => {
    const el = await mount('owner', TODO, [deBaja('name_taken')])
    await abrir(el, 'Joan')
    const ficha = el.querySelector('.detalle')!
    expect(ficha.textContent).toContain('Fogar no llegó a crearlo')
    for (const no of ['Falta quitar', 'memoria', 'papelera', 'Quitado de OpenClaw']) expect(ficha.textContent).not.toContain(no)
  })

  it('un administrador no recupera a otro', async () => {
    const el = await mount('admin', TODO, [deBaja('removed', { role: 'admin' })])
    await abrir(el, 'Joan')
    expect(boton(el, 'Recuperar a Joan')).toBeUndefined()
    expect(el.querySelector('.detalle')?.textContent).toContain('No la puedes recuperar tú')
  })
})
