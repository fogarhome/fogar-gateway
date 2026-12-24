import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp } from 'vue'
import { useSessionStore } from '@/stores/session'
import ConectarView from './ConectarView.vue'

vi.mock('@/components/FondoVivo.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/LineaViva.vue', () => ({ default: { render: () => null } }))
vi.mock('vue-router', () => ({ useRouter: () => ({ replace: vi.fn() }) }))

const ANA = { id: 'u', username: 'ana', display_name: 'Ana', role: 'member' }
const pedir = vi.fn((_url: string, _init: RequestInit) =>
  Promise.resolve(new Response(JSON.stringify({ client_id: 'd', token: 't', user: ANA }), { status: 201 })),
)

async function entrar(): Promise<Record<string, unknown>> {
  const el = document.createElement('div')
  createApp(ConectarView).mount(el)
  const escribir = (campo: string, valor: string) => {
    const input = el.querySelector(campo) as HTMLInputElement
    input.value = valor
    input.dispatchEvent(new Event('input'))
  }
  escribir('input[autocomplete=username]', 'ana')
  escribir('input[type=password]', 'una frase larga')
  el.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }))
  await vi.waitFor(() => expect(useSessionStore().token).toBe('t'))
  return JSON.parse(pedir.mock.lastCall![1].body as string)
}

describe('ConectarView', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    setActivePinia(createPinia())
    vi.stubGlobal('fetch', pedir)
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('volver a entrar tras salir manda el mismo installation_id', async () => {
    const primero = (await entrar()).installation_id
    expect(primero).toMatch(/^[0-9a-f]{64}$/)
    useSessionStore().signOut()
    expect((await entrar()).installation_id).toBe(primero)
  })

  it('sin almacenamiento entra igual, sin el campo', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('bloqueado')
    })
    expect(await entrar()).not.toHaveProperty('installation_id')
  })
})
