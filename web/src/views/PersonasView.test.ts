import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import type { ClientResponse, Home, UserRow } from '@/api/types'
import { useSessionStore } from '@/stores/session'
import PersonasView from './PersonasView.vue'

vi.mock('@/api/admin', () => ({
  createUser: vi.fn(),
  deleteUser: vi.fn(),
  updateUser: vi.fn(),
  listUsers: vi.fn(),
  getHome: vi.fn(),
  updateHome: vi.fn(),
  listClients: vi.fn(),
  getConversationAgents: vi.fn(),
}))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const admin = vi.mocked(await import('@/api/admin'))

const user = (id: string, name: string, is_active = true): UserRow => ({
  id,
  username: id,
  display_name: name,
  role: 'member',
  agent: null,
  allowed_agents: null,
  is_active,
  created_at: '2026-11-20T10:00:00Z',
  effective_agent: 'main',
  agent_shared: false,
})
const client = (id: string, name: string, extra: Partial<ClientResponse> = {}) =>
  ({ id, name, is_active: true, user_id: null, ...extra }) as ClientResponse
const home = (notify: string | null): Home => ({ id: 'h', name: 'Casa', agent: null, notify_client_id: notify })

async function mount() {
  const el = document.createElement('div')
  const pinia = createPinia()
  createApp(PersonasView).use(pinia).mount(el)
  await flush()
  const select = [...el.querySelectorAll('label')]
    .find((l) => l.textContent?.includes('Avisos del hogar en…'))
    ?.querySelector('select') as HTMLSelectElement
  const soyDueno = async () => {
    useSessionStore(pinia).user = { id: 'yo', username: 'yo', display_name: 'Yo', role: 'owner' }
    await flush()
  }
  const soyAdmin = async () => {
    useSessionStore(pinia).user = { id: 'yo', username: 'yo', display_name: 'Yo', role: 'admin' }
    await flush()
  }
  return { el, select, soyDueno, soyAdmin }
}
const flush = async () => {
  for (let i = 0; i < 8; i++) await nextTick()
}

beforeEach(() => {
  vi.clearAllMocks()
  admin.getHome.mockResolvedValue(home(null))
  admin.getConversationAgents.mockResolvedValue({ agents: ['casa', 'joan'], default: 'casa' })
  admin.listUsers.mockResolvedValue([user('u1', 'Ana'), user('u2', 'Luis', false)])
  admin.listClients.mockResolvedValue([
    client('tv', 'Tele'),
    client('off', 'Altavoz', { is_active: false }),
    client('m1', 'Móvil', { user_id: 'u1' }),
    client('m2', 'Tablet', { user_id: 'u2' }),
    client('mudo', 'Radio', { push_enabled: false }),
    client('pantalla', 'Pantalla', { output_mode: ['text'] }),
  ])
})

describe('PersonasView: «Avisos del hogar en…»', () => {
  it('ofrece los aparatos activos del hogar (sin desactivados ni de personas desactivadas) y avisa si no hay', async () => {
    admin.getHome.mockResolvedValue(home(null))
    const { el, select } = await mount()
    expect([...select.options].map((o) => o.textContent)).toEqual(['Ninguno', 'Tele', 'Móvil · de Ana', 'Pantalla (solo texto, no suena)'])
    expect(el.textContent).toContain('Elige dónde suenan los avisos')
  })

  it('elegir uno lo guarda con PATCH /home', async () => {
    admin.getHome.mockResolvedValue(home(null))
    admin.updateHome.mockResolvedValue(home('tv'))
    const { el, select } = await mount()
    select.value = 'tv'
    select.dispatchEvent(new Event('change'))
    await flush()
    expect(admin.updateHome).toHaveBeenCalledWith({ notify_client_id: 'tv' })
    expect(el.textContent).not.toContain('Elige dónde suenan los avisos')
  })

  it('si no puede leer los aparatos, Personas sigue y el selector dice por qué', async () => {
    admin.getHome.mockResolvedValue(home(null))
    admin.listClients.mockRejectedValue(new Error('caído'))
    const { el, select } = await mount()
    expect(select).toBeUndefined()
    expect(el.textContent).toContain('Ana')
    expect(el.textContent).toContain('No pude leer los aparatos del hogar')
    expect(el.textContent).not.toContain('No pude leer las personas')
  })

  it('con uno elegido no avisa', async () => {
    admin.getHome.mockResolvedValue(home('tv'))
    const { el, select } = await mount()
    expect(select.value).toBe('tv')
    expect(el.textContent).not.toContain('Elige dónde suenan los avisos')
  })
})

const boton = (el: Element, texto: string) =>
  [...el.querySelectorAll('button')].find((b) => b.textContent?.trim() === texto) as HTMLButtonElement
const opcion = (el: Element, texto: string) =>
  [...el.querySelectorAll('label.opcion')].find((l) => l.textContent?.trim() === texto)?.querySelector('input') as HTMLInputElement
const pulsar = async (input: HTMLInputElement) => {
  input.checked = input.type === 'radio' ? true : !input.checked
  input.dispatchEvent(new Event('change'))
  await flush()
}

describe('PersonasView: agentes de cada persona', () => {
  async function alta() {
    const { el } = await mount()
    boton(el, 'Añadir una persona').click()
    await flush()
    const [usuario, , clave] = [...el.querySelectorAll<HTMLInputElement>('.alta .campo input')]
    for (const [campo, valor] of [[usuario, 'joan'], [clave, 'contraseña larga']] as const) {
      campo!.value = valor
      campo!.dispatchEvent(new Event('input'))
    }
    const enviar = async () => {
      el.querySelector('.alta')!.dispatchEvent(new Event('submit'))
      await flush()
    }
    return { el, enviar }
  }

  it('dar de alta sin elegir agentes no envía nada y dice qué falta', async () => {
    const { el, enviar } = await alta()
    await enviar()
    expect(admin.createUser).not.toHaveBeenCalled()
    expect(el.textContent).toContain('Elige qué agentes puede usar.')
    await pulsar(opcion(el, 'Solo estos'))
    await enviar()
    expect(admin.createUser).not.toHaveBeenCalled()
    expect(el.textContent).toContain('Marca al menos un agente.')
  })

  it('«Solo estos» envía los marcados y quién la atiende; «Todos», null', async () => {
    admin.createUser.mockResolvedValue(user('u3', 'Joan'))
    const uno = await alta()
    await pulsar(opcion(uno.el, 'Solo estos'))
    await pulsar(opcion(uno.el, 'joan'))
    await uno.enviar()
    expect(admin.createUser).toHaveBeenLastCalledWith(expect.objectContaining({ allowed_agents: ['joan'], agent: 'joan' }))
    const dos = await alta()
    await pulsar(opcion(dos.el, 'Todos'))
    await dos.enviar()
    expect(admin.createUser).toHaveBeenLastCalledWith(expect.objectContaining({ allowed_agents: null }))
  })

  it('al editar conserva los que ya tenía aunque hoy no estén, y quien la atiende es siempre uno marcado', async () => {
    admin.listUsers.mockResolvedValue([{ ...user('u1', 'Ana'), allowed_agents: ['viejo', 'casa'], agent: 'casa' }])
    admin.updateUser.mockResolvedValue(user('u1', 'Ana'))
    const { el } = await mount()
    expect(el.textContent).toContain('solo viejo, casa')
    boton(el, 'Agentes').click()
    await flush()
    expect(opcion(el, 'viejo').checked).toBe(true)
    await pulsar(opcion(el, 'casa'))
    el.querySelector('.edicion form')!.dispatchEvent(new Event('submit'))
    await flush()
    expect(admin.updateUser).toHaveBeenCalledWith('u1', { allowed_agents: ['viejo'], agent: 'viejo' })
  })

  it('un cambio de otro con el editor abierto no esconde lo que se va a guardar, y al cerrar vuelve el foco', async () => {
    const joan = { ...user('u1', 'Joan'), allowed_agents: ['viejo'], agent: 'viejo' }
    admin.listUsers.mockResolvedValue([joan, user('u2', 'Ana')])
    admin.updateUser.mockResolvedValue(joan)
    const { el } = await mount()
    document.body.append(el)
    boton(el, 'Agentes').click()
    await flush()
    admin.listUsers.mockResolvedValue([{ ...joan, allowed_agents: ['casa'], agent: 'casa' }, user('u2', 'Ana')])
    ;[...el.querySelectorAll('button')].filter((b) => b.textContent?.trim() === 'Desactivar')[1]!.click()
    await flush()
    expect(opcion(el, 'viejo').checked).toBe(true)
    boton(el, 'Cancelar').click()
    await flush()
    expect(document.activeElement?.id).toBe('agentes-u1')
    el.remove()
  })

  it('un administrador no ve controles de quien puede más, y a otro administrador no lo quita', async () => {
    admin.listUsers.mockResolvedValue([
      { ...user('yo', 'Yo'), role: 'admin', allowed_agents: ['casa'] },
      user('u1', 'Ana'),
      { ...user('u2', 'Luis'), allowed_agents: ['casa'] },
      { ...user('u3', 'Joan'), role: 'admin', allowed_agents: ['casa'] },
    ])
    const { el, soyAdmin } = await mount()
    await soyAdmin()
    const botones = (n: number) => [...el.querySelectorAll('tbody tr')[n]!.querySelectorAll('button')].map((b) => b.textContent?.trim())
    expect(botones(1)).toEqual([])
    expect(botones(2)).toEqual(['Agentes', 'Desactivar', 'Borrar'])
    expect(botones(3)).toEqual(['Agentes'])
    expect(el.querySelector('#rol-u2')).not.toBeNull()
    expect(el.querySelector('#rol-u3')).toBeNull()
  })

  it('bajar a un dueño pide sus agentes y lo guarda todo junto; cancelar no cambia nada', async () => {
    admin.listUsers.mockResolvedValue([{ ...user('u1', 'Ana'), role: 'owner' }])
    admin.updateUser.mockResolvedValue(user('u1', 'Ana'))
    const { el, soyDueno } = await mount()
    await soyDueno()
    const rol = () => el.querySelector<HTMLSelectElement>('#rol-u1')!
    const bajar = async () => {
      rol().value = 'member'
      rol().dispatchEvent(new Event('change'))
      await flush()
    }
    const guardar = async () => {
      el.querySelector('.edicion form')!.dispatchEvent(new Event('submit'))
      await flush()
    }
    await bajar()
    await guardar()
    expect(el.textContent).toContain('Elige qué agentes puede usar.')
    boton(el, 'Cancelar').click()
    await flush()
    expect(rol().value).toBe('owner')
    expect(admin.updateUser).not.toHaveBeenCalled()
    await bajar()
    await pulsar(opcion(el, 'Solo estos'))
    await pulsar(opcion(el, 'joan'))
    await guardar()
    expect(admin.updateUser).toHaveBeenCalledWith('u1', { role: 'member', allowed_agents: ['joan'], agent: 'joan' })
  })

  it('sin la lista de agentes no se puede limitar a nadie', async () => {
    admin.getConversationAgents.mockRejectedValue(new Error('caído'))
    const { el } = await alta()
    expect(opcion(el, 'Solo estos').disabled).toBe(true)
    expect(el.textContent).toContain('No pude leer los agentes de OpenClaw')
  })
})
