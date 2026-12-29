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

  it('con la contraseña que puso otra persona, pide la suya y entra con ella', async () => {
    pedir.mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'password_change_required' }), { status: 403 }))
    const el = document.createElement('div')
    createApp(ConectarView).mount(el)
    const escribir = (input: HTMLInputElement, valor: string) => {
      input.value = valor
      input.dispatchEvent(new Event('input'))
    }
    const enviar = () => el.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }))
    escribir(el.querySelector('input[autocomplete=username]')!, 'ana')
    escribir(el.querySelector('input[autocomplete=current-password]')!, 'la que me dieron')
    enviar()
    await vi.waitFor(() => expect(el.querySelectorAll('input[autocomplete=new-password]')).toHaveLength(2))
    expect(el.textContent).toContain('Elige ahora la tuya')
    expect(el.textContent).not.toContain('Sin HTTPS')
    const campos = el.querySelectorAll<HTMLInputElement>('input[autocomplete=new-password]')
    const [nueva, repite] = [campos[0]!, campos[1]!]
    escribir(nueva, 'solo la se yo')
    escribir(repite, 'otra distinta')
    const pedidas = pedir.mock.calls.length
    enviar()
    // El aviso sale en el siguiente pintado de Vue, no en el mismo instante del envío.
    await vi.waitFor(() => expect(el.textContent).toContain('Las dos no coinciden'))
    expect(pedir.mock.calls.length).toBe(pedidas)
    escribir(repite, 'solo la se yo')
    enviar()
    await vi.waitFor(() => expect(useSessionStore().token).toBe('t'))
    const body = JSON.parse(pedir.mock.lastCall![1].body as string)
    expect([body.password, body.new_password]).toEqual(['la que me dieron', 'solo la se yo'])
  })

  it('una cuenta de antes que ya se usaba: dice dónde cambiarla', async () => {
    pedir.mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'password_change_on_device' }), { status: 403 }))
    const el = document.createElement('div')
    createApp(ConectarView).mount(el)
    for (const [sel, valor] of [['input[autocomplete=username]', 'ana'], ['input[type=password]', 'la de antes']] as const) {
      const input = el.querySelector(sel) as HTMLInputElement
      input.value = valor
      input.dispatchEvent(new Event('input'))
    }
    el.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await vi.waitFor(() => expect(el.textContent).toContain('fogar-gw users reset-password'))
    expect(el.querySelectorAll('input[autocomplete=new-password]')).toHaveLength(0)
  })

  it('sin almacenamiento entra igual, sin el campo', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('bloqueado')
    })
    expect(await entrar()).not.toHaveProperty('installation_id')
  })
})
