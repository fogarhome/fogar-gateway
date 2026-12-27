import { beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { ApiError } from '@/api/http'
import { clearToasts, toasts } from '@/lib/toasts'

vi.mock('@/api/admin', () => ({ listClients: vi.fn(), sayThrough: vi.fn() }))
const { listClients, sayThrough } = vi.mocked(await import('@/api/admin'))
import DecirAlgo from './DecirAlgo.vue'

const tick = async () => {
  for (let i = 0; i < 10; i++) await nextTick()
}
const aparato = (id: string, extra = {}) => ({ id, name: id, user_id: null, client_type: 'screen', is_active: true, push_enabled: true, output_mode: null, connected: true, ...extra })
const salir = vi.fn()

async function montar() {
  const el = document.createElement('div')
  document.body.appendChild(el)
  createApp(DecirAlgo, { onSalir: salir }).use(createPinia()).mount(el)
  await tick()
  return el
}
async function decir(el: HTMLElement, texto: string) {
  const campo = el.querySelector('input')!
  campo.value = texto
  campo.dispatchEvent(new Event('input'))
  await tick()
  el.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }))
  await tick()
}

beforeEach(() => {
  vi.clearAllMocks()
  clearToasts()
  document.body.innerHTML = ''
  listClients.mockResolvedValue([
    aparato('apagado', { connected: false }),
    aparato('cocina'),
    aparato('movil', { user_id: 'u1' }),
    aparato('ha', { client_type: 'ha' }),
    aparato('callado', { push_enabled: false }),
    aparato('lector', { output_mode: ['text'] }),
  ] as never)
})

it('ofrece solo los aparatos de la casa que suenan, con uno conectado ya elegido, y manda lo escrito', async () => {
  sayThrough.mockResolvedValue({ ok: true })
  const el = await montar()
  expect([...el.querySelectorAll('option')].map((o) => o.textContent)).toEqual(['apagado (sin conexión)', 'cocina'])
  await decir(el, '  La cena está lista ')
  expect(sayThrough).toHaveBeenCalledWith('cocina', 'La cena está lista')
  expect(toasts[0]?.title).toBe('Enviado a cocina')
  expect(el.querySelector('input')!.value).toBe('')
})

it('ni vacío ni demasiado largo se manda', async () => {
  const el = await montar()
  await decir(el, '   ')
  await decir(el, 'x'.repeat(1001))
  expect(sayThrough).not.toHaveBeenCalled()
  expect(el.textContent).toContain('Como mucho 1000 caracteres.')
})

it('si no suena, dice por qué y guarda lo escrito; un 401 saca de la sesión', async () => {
  sayThrough.mockRejectedValueOnce(new ApiError('conflict', 409, 'device_offline', { code: 'device_offline' }))
  const el = await montar()
  await decir(el, 'Hola')
  expect(JSON.stringify(toasts)).toContain('Está apagado o sin conexión.')
  expect(el.querySelector('input')!.value).toBe('Hola')
  sayThrough.mockRejectedValueOnce(new ApiError('unauthorized', 401, 'x'))
  await decir(el, 'Hola')
  expect(salir).toHaveBeenCalled()
})
