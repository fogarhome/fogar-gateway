import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import type { Me } from '@/api/types'
import { useSessionStore } from '@/stores/session'
import VocabularioView from './VocabularioView.vue'

vi.mock('@/api/admin', () => ({ getMe: vi.fn() }))
vi.mock('@/api/vocabulary', () => ({ listTerms: vi.fn(), listRules: vi.fn() }))
const admin = vi.mocked(await import('@/api/admin'))
const vocabulary = vi.mocked(await import('@/api/vocabulary'))

const USER = { id: 'u1', username: 'ana', display_name: 'Ana', role: 'member' as const }
const me = (home: Me['home']): Me => ({ user: USER, home, device: null, notify_client_id: null })
const flush = async () => {
  for (let i = 0; i < 10; i++) await nextTick()
}

async function mount(levels: string[]) {
  const pinia = createPinia()
  setActivePinia(pinia)
  useSessionStore().signIn('tok', 'd1', USER, false, [], levels)
  const el = document.createElement('div')
  createApp(VocabularioView).use(pinia).mount(el)
  await flush()
  return el
}

beforeEach(() => {
  vi.clearAllMocks()
  vocabulary.listTerms.mockResolvedValue([])
  vocabulary.listRules.mockResolvedValue([])
  admin.getMe.mockResolvedValue(me({ id: 'casa', name: 'Casa' }))
})

describe('VocabularioView', () => {
  it('a member sees only their own vocabulary and never asks for the household', async () => {
    const el = await mount(['read', 'operate'])
    expect(el.querySelector('h1')?.textContent).toBe('Mi vocabulario')
    expect([...el.querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['Lo mío'])
    expect(admin.getMe).not.toHaveBeenCalled()
    expect(vocabulary.listTerms.mock.calls.map((c) => c[0])).toEqual([{ kind: 'me' }])
  })

  it('whoever looks after the household also sees the household’s', async () => {
    const el = await mount(['read', 'operate', 'sensitive', 'manage'])
    expect([...el.querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['Lo mío', 'Del hogar'])
    expect(vocabulary.listTerms.mock.calls.map((c) => c[0])).toEqual([{ kind: 'me' }, { kind: 'home', id: 'casa' }])
  })

  it('without the household (no home, or /auth/me fails) it shows just what is theirs', async () => {
    admin.getMe.mockResolvedValue(me(null))
    expect([...(await mount(['manage'])).querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['Lo mío'])
    admin.getMe.mockRejectedValue(new Error('x'))
    expect([...(await mount(['manage'])).querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['Lo mío'])
  })
})
