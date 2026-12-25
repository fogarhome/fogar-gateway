import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, nextTick } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { ApiError } from '@/api/http'
import type { ClientResponse, ClientWithKey, UserRow } from '@/api/types'
import { clearToasts, toasts } from '@/lib/toasts'
import { useSessionStore, type Role } from '@/stores/session'
import ClienteView from './ClienteView.vue'

vi.mock('@/api/admin', () => ({
  getClient: vi.fn(),
  rotateClientKey: vi.fn(),
  updateClient: vi.fn(),
  deleteClient: vi.fn(),
  listClients: vi.fn(() => Promise.resolve([])),
  listUsers: vi.fn(() => Promise.resolve([])),
}))
const admin = await import('@/api/admin')
const getClient = vi.mocked(admin.getClient)
const rotateClientKey = vi.mocked(admin.rotateClientKey)
const deleteClient = vi.mocked(admin.deleteClient)
const updateClient = vi.mocked(admin.updateClient)
const listUsers = vi.mocked(admin.listUsers)
vi.mock('@/api/tools', () => ({
  getProfiles: vi.fn(() => Promise.resolve([])),
  linkProfile: vi.fn(),
  deleteProfile: vi.fn(),
  getFamilies: vi.fn(() => Promise.resolve([])),
  assignFamily: vi.fn(),
}))
const toolsApi = await import('@/api/tools')
const getProfiles = vi.mocked(toolsApi.getProfiles)
const getFamilies = vi.mocked(toolsApi.getFamilies)
const assignFamily = vi.mocked(toolsApi.assignFamily)

const cliente: ClientResponse = {
  id: 'c1',
  name: 'Tele',
  key_fp: 'abcd1234',
  is_active: true,
  client_type: null,
  default_agent: null,
  allowed_agents: null,
  created_at: '2026-11-17T10:00:00Z',
  stt_language: 'es',
  stt_vad_thold: 0.5,
  tts_voice: 'v',
  tts_speed: 1,
  output_mode: null,
  silence_timeout_s: 10,
  push_enabled: false,
  tool_calls_enabled: false,
}

const flush = async () => {
  for (let i = 0; i < 5; i++) await nextTick()
}
async function mount(role?: Role) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/clientes/:id', component: ClienteView },
      { path: '/otra', component: defineComponent({ render: () => null }) },
      { path: '/clientes', component: defineComponent({ render: () => null }) },
    ],
  })
  await router.push('/clientes/c1')
  const el = document.createElement('div')
  const pinia = createPinia()
  setActivePinia(pinia)
  if (role) {
    useSessionStore().user = { id: 'yo', username: 'yo', display_name: 'Yo', role }
    // Lo de admin lo da el gateway (`manage` en los niveles de /auth/me): dueño o admin con `home:admin`.
    useSessionStore().levels = role === 'member' ? ['read', 'operate'] : ['read', 'operate', 'sensitive', 'manage']
  }
  createApp(RouterView).use(pinia).use(router).mount(el)
  await flush()
  const boton = (texto: string) =>
    [...el.querySelectorAll('button')].find((b) => b.textContent?.includes(texto)) as HTMLButtonElement
  return { el, router, boton }
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
  clearToasts()
  getClient.mockResolvedValue(cliente)
})

afterEach(() => vi.useRealTimers())

describe('ClienteView: rotar la clave', () => {
  it('salir o recargar con el POST de rotar en curso pide confirmación', async () => {
    rotateClientKey.mockReturnValue(new Promise(() => undefined))
    const { router, boton } = await mount()
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    const recarga = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(recarga)
    expect(recarga.defaultPrevented).toBe(true)
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await router.push('/otra')
    expect(confirm).toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/clientes/c1')
  })

  it('la clave rotada no se queda en el cliente', async () => {
    const r: ClientWithKey = { ...cliente, key_fp: 'ffff0000', client_key: 'k'.repeat(40) }
    rotateClientKey.mockResolvedValue(r)
    const { el, boton } = await mount()
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    expect((el.querySelector('input[readonly]') as HTMLInputElement).value).toBe(r.client_key)
    expect(el.textContent).toContain('ffff')
  })
})

describe('ClienteView: acciones que no se repiten ni engañan (G-r6-2..4)', () => {
  it('un doble clic en «Rotar ahora» rota una sola vez', async () => {
    rotateClientKey.mockReturnValue(new Promise(() => undefined))
    const { boton } = await mount()
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    expect(rotateClientKey).toHaveBeenCalledTimes(1)
  })

  it('sin respuesta al rotar relee la huella antes de enseñarla (G-r7-1)', async () => {
    rotateClientKey.mockRejectedValue(new ApiError('network', 0, 'No llego al gateway'))
    const { el, boton } = await mount()
    vi.useFakeTimers()
    // la primera lectura se adelanta a la rotación; la segunda ya la ve. Otro nombre: solo se toma la huella
    getClient.mockResolvedValueOnce(cliente).mockResolvedValue({ ...cliente, name: 'Renombrado', key_fp: 'ffff0000' })
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    expect(toasts.map((t) => t.title)).toEqual(['No sé si se rotó la clave'])
    expect(el.textContent).toContain('huella sin comprobar')
    expect(el.textContent).not.toContain('abcd')
    await vi.advanceTimersByTimeAsync(3000)
    vi.useRealTimers()
    await flush()
    expect(toasts[0]!.title).toBe('Sí se rotó la clave')
    expect(el.textContent).toContain('ffff')
    expect(el.querySelector('h1')!.textContent).toBe('Tele')
  })

  it('una lectura que se adelantó y luego fallos no cuentan como comprobada (G-r7-1)', async () => {
    rotateClientKey.mockRejectedValue(new ApiError('network', 0, 'No llego al gateway'))
    const { el, boton } = await mount()
    vi.useFakeTimers()
    getClient.mockResolvedValueOnce(cliente).mockRejectedValue(new ApiError('network', 0, 'No llego al gateway'))
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await vi.advanceTimersByTimeAsync(3000)
    vi.useRealTimers()
    await flush()
    expect(toasts[0]!.title).toBe('No he podido comprobarlo')
    expect(el.textContent).toContain('huella sin comprobar')
  })

  it('mientras relee la huella no deja rotar otra vez; si no cambia, lo dice (G-r7-1)', async () => {
    rotateClientKey.mockRejectedValue(new ApiError('network', 0, 'No llego al gateway'))
    const { el, boton } = await mount()
    vi.useFakeTimers()
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    expect(boton('Rotar clave').disabled).toBe(true)
    await vi.advanceTimersByTimeAsync(3000)
    vi.useRealTimers()
    await flush()
    expect(getClient).toHaveBeenCalledTimes(4) // la carga y 3 lecturas con la misma huella
    expect(toasts[0]!.title).toBe('La huella no ha cambiado')
    expect(toasts[0]!.body).toMatch(/Parece que no se rotó/)
    expect(el.textContent).toContain('huella abcd 1234')
    expect(boton('Rotar clave').disabled).toBe(false)
  })

  it('si no puede releer la huella, no enseña la vieja y pide recargar (G-r7-1)', async () => {
    rotateClientKey.mockRejectedValue(new ApiError('network', 0, 'No llego al gateway'))
    const { el, boton } = await mount()
    vi.useFakeTimers()
    getClient.mockRejectedValue(new ApiError('network', 0, 'No llego al gateway'))
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await vi.advanceTimersByTimeAsync(3000)
    vi.useRealTimers()
    await flush()
    expect(getClient).toHaveBeenCalledTimes(4) // la carga y 3 intentos
    expect(toasts[0]!.title).toBe('No he podido comprobarlo')
    expect(toasts[0]!.body).toMatch(/Recarga la página/)
    expect(el.textContent).toContain('huella sin comprobar')
    expect(el.textContent).not.toContain('abcd')
  })

  it('con error HTTP al rotar, la clave de antes sigue valiendo', async () => {
    rotateClientKey.mockRejectedValue(new ApiError('server', 500, 'x'))
    const { boton } = await mount()
    boton('Rotar clave').click()
    await flush()
    boton('Rotar ahora').click()
    await flush()
    expect(toasts.map((t) => t.body)).toEqual(['La clave de antes sigue valiendo.'])
  })

  it('borrar con cambios sin guardar sale sin preguntar', async () => {
    deleteClient.mockResolvedValue(undefined)
    const { el, router, boton } = await mount()
    const nombre = el.querySelector('form input') as HTMLInputElement
    nombre.value = 'Otro nombre'
    nombre.dispatchEvent(new Event('input'))
    await flush()
    boton('Borrar…').click()
    await flush()
    const confirmar = el.querySelector('form.confirmar input') as HTMLInputElement
    confirmar.value = 'Tele'
    confirmar.dispatchEvent(new Event('input'))
    await flush()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    el.querySelector('form.confirmar')!.dispatchEvent(new Event('submit'))
    await flush()
    await new Promise((r) => setTimeout(r, 0)) // la navegación resuelve fuera de los ticks de Vue
    expect(deleteClient).toHaveBeenCalled()
    expect(confirm).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/clientes')
  })

  it('un 404 al borrar es que ya estaba borrado: sale a la lista (G-r7-4)', async () => {
    deleteClient.mockRejectedValue(new ApiError('not-found', 404, 'x'))
    const { el, router, boton } = await mount()
    boton('Borrar…').click()
    await flush()
    const confirmar = el.querySelector('form.confirmar input') as HTMLInputElement
    confirmar.value = 'Tele'
    confirmar.dispatchEvent(new Event('input'))
    await flush()
    el.querySelector('form.confirmar')!.dispatchEvent(new Event('submit'))
    await flush()
    await new Promise((r) => setTimeout(r, 0))
    expect(toasts.map((t) => t.title)).toEqual(['«Tele» borrado'])
    expect(router.currentRoute.value.path).toBe('/clientes')
  })
})

describe('ClienteView: el aparato personal de un dueño (#441)', () => {
  const persona = (id: string, role: Role): UserRow => ({
    id, username: id, display_name: id === 'u-ana' ? 'Ana' : 'Luis', role, agent: null, allowed_agents: null, is_active: true,
    created_at: '2026-11-17T10:00:00Z', effective_agent: null, agent_shared: null,
  })
  beforeEach(() => {
    listUsers.mockResolvedValue([persona('u-ana', 'owner'), persona('u-luis', 'member')])
  })

  it('a un administrador no le ofrece cambiarlo y le dice de quién es', async () => {
    getClient.mockResolvedValue({ ...cliente, user_id: 'u-ana' })
    const { el, boton } = await mount('admin')
    expect(el.textContent).toContain('Es un aparato de Ana: solo lo cambia él.')
    expect(boton('Rotar clave')).toBeUndefined()
    expect(boton('Borrar…')).toBeUndefined()
    expect(boton('Desactivar')).toBeUndefined()
    expect(el.querySelector('form input')!.matches(':disabled')).toBe(true)
  })

  it('al dueño, y al administrador con un aparato del hogar o de un miembro, sí', async () => {
    for (const [role, userId] of [['owner', 'u-ana'], ['admin', null], ['admin', 'u-luis']] as const) {
      getClient.mockResolvedValue({ ...cliente, user_id: userId })
      const { el, boton } = await mount(role)
      expect(el.textContent).not.toContain('solo lo cambia él')
      expect(boton('Rotar clave')).toBeDefined()
      expect(el.querySelector('form input')!.matches(':disabled')).toBe(false)
    }
  })

  it('si aun así llega un 403 owner_only, lo dice con una frase', async () => {
    listUsers.mockRejectedValue(new ApiError('forbidden', 403, 'missing_scope'))
    getClient.mockResolvedValue({ ...cliente, user_id: 'u-ana' })
    updateClient.mockRejectedValue(new ApiError('forbidden', 403, 'owner_only'))
    const { boton } = await mount('admin')
    boton('Desactivar').click()
    await flush()
    expect(toasts.map((t) => t.body)).toEqual(['Es un aparato de un dueño: solo lo cambia él.'])
  })
})

describe('ClienteView: «Controlar la casa» (#464)', () => {
  const casilla = (el: HTMLElement) =>
    [...el.querySelectorAll('label')].find((l) => l.textContent?.includes('Controlar la casa'))?.querySelector('input') as HTMLInputElement | undefined

  it('en un aparato del hogar, marcarla guarda home:control con sus demás scopes', async () => {
    const hogar = { ...cliente, user_id: null, scopes: ['conversations:read', 'conversations:write'] }
    getClient.mockResolvedValue(hogar)
    updateClient.mockResolvedValue({ ...hogar, scopes: [...hogar.scopes, 'home:control'] })
    const { el, boton } = await mount('owner')
    const c = casilla(el)!
    expect(c.checked).toBe(false)
    c.checked = true
    c.dispatchEvent(new Event('change'))
    await flush()
    expect(boton('Guardar cambios')).toBeDefined()
    el.querySelector('form.ajustes')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await flush()
    expect(updateClient).toHaveBeenCalledWith('c1', { scopes: ['conversations:read', 'conversations:write', 'home:control'] })
    expect(casilla(el)!.checked).toBe(true)
  })

  it('en el aparato de una persona no se ofrece: lo pide ella al iniciar sesión', async () => {
    getClient.mockResolvedValue({ ...cliente, user_id: 'u9', scopes: ['conversations:write'] })
    const { el } = await mount('owner')
    expect(casilla(el)).toBeUndefined()
  })
})

describe('ClienteView: herramientas para el agente (#480)', () => {
  const casilla = (el: HTMLElement) =>
    [...el.querySelectorAll('label')].find((l) => l.textContent?.includes('Ofrece herramientas al agente'))?.querySelector('input') as HTMLInputElement
  const enviar = async (el: HTMLElement) => {
    el.querySelector('form.ajustes')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await flush()
  }

  it('marcarla guarda tools:provide con sus demás scopes', async () => {
    const hogar = { ...cliente, user_id: null, scopes: ['conversations:write'] }
    getClient.mockResolvedValue(hogar)
    updateClient.mockResolvedValue({ ...hogar, scopes: ['conversations:write', 'tools:provide'] })
    const { el } = await mount('owner')
    expect(casilla(el).checked).toBe(false)
    casilla(el).checked = true
    casilla(el).dispatchEvent(new Event('change'))
    await flush()
    await enviar(el)
    expect(updateClient).toHaveBeenCalledWith('c1', { scopes: ['conversations:write', 'tools:provide'] })
    expect(casilla(el).checked).toBe(true)
  })

  it('con el aparato ya marcado, la casilla viene marcada', async () => {
    getClient.mockResolvedValue({ ...cliente, client_type: 'screen', scopes: ['conversations:write', 'tools:provide'] })
    expect(casilla((await mount('owner')).el).checked).toBe(true)
  })

  it('cambiar el tipo a Pantalla la marca por defecto, como hace el gateway al emparejar', async () => {
    getClient.mockResolvedValue({ ...cliente, scopes: ['conversations:write'] })
    const { el } = await mount('owner')
    const tipo = el.querySelector('#tipo') as HTMLSelectElement
    tipo.value = 'screen'
    tipo.dispatchEvent(new Event('change'))
    await flush()
    expect(casilla(el).checked).toBe(true)
  })

  it('descartar los cambios no marca la casilla aunque el tipo original sea Pantalla', async () => {
    getClient.mockResolvedValue({ ...cliente, client_type: 'screen', scopes: ['conversations:write'] })
    const { el, boton } = await mount('owner')
    const tipo = el.querySelector('#tipo') as HTMLSelectElement
    tipo.value = 'app'
    tipo.dispatchEvent(new Event('change'))
    await flush()
    boton('Descartar').click()
    await flush()
    expect(casilla(el).checked).toBe(false)
    expect(boton('Guardar cambios')).toBeUndefined()
  })

  it('con herramientas declaradas, enseña «Herramientas para el agente»; sin ellas, no', async () => {
    getClient.mockResolvedValue({ ...cliente, tools: { family: 'tv', online: true, tools: [{ name: 'tv_activity', confirm: false }] } })
    const { el } = await mount('owner')
    expect(el.textContent).toContain('Herramientas para el agente')
    expect(el.textContent).toContain('tv_activity')
    getClient.mockResolvedValue({ ...cliente, tools: null })
    expect((await mount('owner')).el.textContent).not.toContain('Herramientas para el agente')
  })

  it('guardar otros ajustes no hace desaparecer las herramientas (el PATCH no las trae)', async () => {
    const tools = { family: 'tv', online: true, tools: [{ name: 'tv_activity', confirm: false }] }
    getClient.mockResolvedValue({ ...cliente, tools })
    updateClient.mockResolvedValue({ ...cliente, name: 'Tele 2' })
    const { el } = await mount('owner')
    const nombre = el.querySelector('form input') as HTMLInputElement
    nombre.value = 'Tele 2'
    nombre.dispatchEvent(new Event('input'))
    await flush()
    await enviar(el)
    expect(updateClient).toHaveBeenCalled()
    expect(el.textContent).toContain('tv_activity')
  })

  it('tras dejar libre la familia relee el aparato: sus herramientas se van', async () => {
    const tools = { family: 'tv', online: true, tools: [{ name: 'tv_activity', confirm: false }] }
    const tele = { ...cliente, scopes: ['conversations:write', 'tools:provide'] }
    getClient.mockResolvedValueOnce({ ...tele, tools }).mockResolvedValue({ ...tele, tools: null })
    getFamilies.mockResolvedValue([{ family: 'tv', device_id: 'c1', assigned: true }])
    assignFamily.mockResolvedValue({ family: 'tv', device_id: null, assigned: false })
    const { el, boton } = await mount('owner')
    expect(el.textContent).toContain('Herramientas para el agente')
    boton('Dejarla libre').click()
    await flush()
    expect(assignFamily).toHaveBeenCalledWith('tv', null)
    expect(getClient).toHaveBeenCalledTimes(2)
    expect(el.textContent).not.toContain('Herramientas para el agente')
  })

  it('«Perfiles personales» solo se piden a un admin', async () => {
    const { el } = await mount('member')
    expect(el.textContent).not.toContain('Perfiles personales')
    expect(getProfiles).not.toHaveBeenCalled()
    getProfiles.mockResolvedValue([{ id: 'netflix:sito', label: 'Sito', seen_at: '2026-12-03T10:00:00Z', present: true, user: null }])
    expect((await mount('admin')).el.textContent).toContain('Perfiles personales')
  })

  it('un dueño ve a las personas en el selector de perfiles, como un admin', async () => {
    listUsers.mockResolvedValue([
      { id: 'u-luis', username: 'luis', display_name: 'Luis', role: 'member', agent: null, allowed_agents: null, is_active: true, created_at: '2026-11-17T10:00:00Z', effective_agent: null, agent_shared: null },
    ])
    getProfiles.mockResolvedValue([{ id: 'netflix:sito', label: 'Sito', seen_at: '2026-12-03T10:00:00Z', present: true, user: null }])
    const { el } = await mount('owner')
    expect(listUsers).toHaveBeenCalled()
    expect([...el.querySelectorAll('.perfiles option')].map((o) => o.textContent)).toContain('Luis')
  })
})
