import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { DeviceProfile, UserRow } from '@/api/types'
import PerfilesAparato from './PerfilesAparato.vue'

vi.mock('@/api/tools', () => ({ getProfiles: vi.fn(), linkProfile: vi.fn(), deleteProfile: vi.fn() }))
const tools = await import('@/api/tools')
const getProfiles = vi.mocked(tools.getProfiles)
const linkProfile = vi.mocked(tools.linkProfile)
const deleteProfile = vi.mocked(tools.deleteProfile)

const personas = [
  { id: 'u1', display_name: 'Sito', is_active: true },
  { id: 'u2', display_name: 'Ana', is_active: true },
  { id: 'u3', display_name: 'Baja', is_active: false },
] as UserRow[]

const perfil = (p: Partial<DeviceProfile>): DeviceProfile => ({ id: 'netflix:sito', label: 'Sito', seen_at: '2026-12-03T10:00:00Z', present: true, user: null, ...p })

const flush = async () => {
  for (let i = 0; i < 5; i++) await nextTick()
}
async function mount() {
  const el = document.createElement('div')
  createApp({ render: () => h(PerfilesAparato, { clientId: 'c1', personas }) }).mount(el)
  await flush()
  return el
}
const select = (el: HTMLElement) => el.querySelector('select') as HTMLSelectElement

beforeEach(() => {
  vi.clearAllMocks()
  getProfiles.mockResolvedValue([perfil({})])
  linkProfile.mockResolvedValue(undefined)
})

describe('PerfilesAparato', () => {
  it('sin perfiles no pinta nada', async () => {
    getProfiles.mockResolvedValue([])
    expect((await mount()).querySelector('section')).toBeNull()
  })

  it('cada perfil con su selector: «Sin enlazar» por defecto y solo personas activas', async () => {
    const el = await mount()
    expect(el.querySelector('h2')?.textContent).toBe('Perfiles personales')
    expect(select(el).value).toBe('')
    expect(select(el).getAttribute('aria-label') ?? el.querySelector(`label[for="${select(el).id}"]`)?.textContent).toContain('Sito')
    expect([...select(el).options].map((o) => o.textContent)).toEqual(['Sin enlazar', 'Sito', 'Ana'])
  })

  it('elegir una persona hace el PUT', async () => {
    const el = await mount()
    select(el).value = 'u2'
    select(el).dispatchEvent(new Event('change'))
    await flush()
    expect(linkProfile).toHaveBeenCalledWith('c1', 'netflix:sito', 'u2')
    expect(getProfiles).toHaveBeenCalledTimes(2) // se relee: lo que se ve es lo guardado
  })

  it('elegir «Sin enlazar» manda user_id null', async () => {
    getProfiles.mockResolvedValue([perfil({ user: { id: 'u1', name: 'Sito' } })])
    const el = await mount()
    expect(select(el).value).toBe('u1')
    select(el).value = ''
    select(el).dispatchEvent(new Event('change'))
    await flush()
    expect(linkProfile).toHaveBeenCalledWith('c1', 'netflix:sito', null)
  })

  it('profile_conflict enseña el mensaje fijo y vuelve a lo guardado', async () => {
    linkProfile.mockRejectedValue(new ApiError('conflict', 409, 'profile_conflict', { code: 'profile_conflict' }))
    const el = await mount()
    select(el).value = 'u1'
    select(el).dispatchEvent(new Event('change'))
    await flush()
    const alerta = el.querySelector('[role="alert"]')
    expect(alerta?.textContent).toBe('Esa persona ya tiene otro perfil de este tipo en el aparato. Desenlázalo antes.')
    expect(select(el).value).toBe('')
  })

  it('si esa persona puede más que tú, lo dice', async () => {
    linkProfile.mockRejectedValue(new ApiError('forbidden', 403, 'beyond_you'))
    const el = await mount()
    select(el).value = 'u1'
    select(el).dispatchEvent(new Event('change'))
    await flush()
    expect(el.querySelector('[role="alert"]')?.textContent).toContain('Puede algo que tú no')
  })

  it('un perfil que desapareció se puede quitar; uno presente, no', async () => {
    getProfiles.mockResolvedValue([perfil({}), perfil({ id: 'netflix:viejo', label: 'Viejo', present: false })])
    const el = await mount()
    const quitar = [...el.querySelectorAll('button')]
    expect(quitar).toHaveLength(1)
    expect(quitar[0]?.getAttribute('aria-label')).toBe('Quitar el perfil Viejo')
    quitar[0]?.click()
    await flush()
    expect(deleteProfile).toHaveBeenCalledWith('c1', 'netflix:viejo')
  })

  it('si la carga falla enseña un aviso fijo en lugar de esconder la sección', async () => {
    getProfiles.mockRejectedValue(new ApiError('forbidden', 403, 'missing_scope'))
    const el = await mount()
    expect(el.querySelector('h2')?.textContent).toBe('Perfiles personales')
    expect(el.querySelector('[role="alert"]')?.textContent).toBe('No he podido leer los perfiles. Prueba otra vez.')
  })

  it('id y for de cada selector salen del índice, no del id que declara el aparato', async () => {
    getProfiles.mockResolvedValue([perfil({ id: 'x"> <b>' }), perfil({ id: 'netflix:ana', label: 'Ana' })])
    const el = await mount()
    const selects = [...el.querySelectorAll('select')]
    expect(selects.map((s) => s.id)).toEqual(['perfil-0', 'perfil-1'])
    expect([...el.querySelectorAll('label')].map((l) => l.getAttribute('for'))).toEqual(['perfil-0', 'perfil-1'])
  })
})
