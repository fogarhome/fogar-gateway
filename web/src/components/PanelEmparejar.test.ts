import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { AccessRoute, GatewayState, PairingOpened } from '@/api/types'
import { useLiveStore } from '@/stores/live'
import PanelEmparejar from './PanelEmparejar.vue'

vi.mock('@/api/admin', () => ({
  openPairing: vi.fn(),
  getPairing: vi.fn(),
  cancelPairing: vi.fn(() => Promise.resolve()),
  listPairings: vi.fn(() => Promise.resolve([])),
  listClients: vi.fn(() => Promise.resolve([])),
  getAccess: vi.fn(() => Promise.resolve({ docker: false, routes: [] })),
}))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const { toast } = vi.mocked(await import('@/lib/toasts'))
const admin = await import('@/api/admin')
const listClients = vi.mocked(admin.listClients)
const openPairing = vi.mocked(admin.openPairing)
const getPairing = vi.mocked(admin.getPairing)
const cancelPairing = vi.mocked(admin.cancelPairing)
const listPairings = vi.mocked(admin.listPairings)
const getAccess = vi.mocked(admin.getAccess)

const via = (kind: string, url: string, extra: Partial<AccessRoute> = {}): AccessRoute => ({
  kind,
  url,
  https: url.startsWith('https'),
  status: 'unverified',
  detail: '',
  recommended: false,
  ...extra,
})

const codigo = (id: string, expira = new Date(Date.now() + 600_000)): PairingOpened => ({
  id,
  code: '123456',
  state: 'open',
  burned: false,
  expires_at: expira.toISOString(),
  client_id: null,
  client_name: null,
  template: {},
})

function pendiente<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => (resolve = r))
  return { promise, resolve }
}

function mount(onEmparejado = vi.fn()) {
  const el = document.createElement('div')
  const pinia = createPinia()
  const app = createApp({ render: () => h(PanelEmparejar, { onEmparejado }) }).use(pinia)
  app.mount(el)
  const boton = (texto: string) =>
    [...el.querySelectorAll('button')].find((b) => b.textContent?.includes(texto)) as HTMLButtonElement
  return { el, app, boton, pinia }
}
const flush = async () => {
  for (let i = 0; i < 5; i++) await nextTick()
}

beforeEach(() => {
  vi.clearAllMocks()
  getPairing.mockResolvedValue({ ...codigo('c1'), state: 'open' })
})
afterEach(() => vi.useRealTimers())

describe('PanelEmparejar: ningún código queda abierto sin verse', () => {
  it('«Cancelar» con el POST en curso anula el código cuando llega', async () => {
    const p = pendiente<PairingOpened>()
    openPairing.mockReturnValue(p.promise)
    const { boton, app } = mount()
    boton('Cerrar').click()
    expect(cancelPairing).not.toHaveBeenCalled()
    p.resolve(codigo('c1'))
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c1')
    app.unmount()
    expect(cancelPairing).toHaveBeenCalledTimes(1)
  })

  it('desmontar con el POST en curso anula el código cuando llega', async () => {
    const p = pendiente<PairingOpened>()
    openPairing.mockReturnValue(p.promise)
    const { app } = mount()
    app.unmount()
    p.resolve(codigo('c1'))
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c1')
  })

  it('con el reloj del navegador adelantado, la cuenta atrás va desde que llega y «Cancelar» lo anula', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'performance', 'setInterval', 'clearInterval'] })
    const servidor = new Date('2026-11-17T10:00:00Z')
    vi.setSystemTime(new Date(servidor.getTime() + 15 * 60_000)) // 15 min adelantado
    openPairing.mockResolvedValue(codigo('c1', new Date(servidor.getTime() + 600_000)))
    const { el, boton } = mount()
    await flush()
    vi.advanceTimersByTime(1000)
    await flush()
    expect(el.textContent).toContain('caduca en 9:54') // 10 min − 5 s de margen − 1 s
    boton('Cancelar').click()
    expect(cancelPairing).toHaveBeenCalledWith('c1')
  })

  it('caducado aquí: «Otro código» y el desmontaje anulan el anterior', async () => {
    openPairing.mockResolvedValueOnce(codigo('c1')).mockResolvedValueOnce(codigo('c2'))
    getPairing.mockResolvedValueOnce({ ...codigo('c1'), state: 'expired' })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const { boton, app } = mount()
    await flush()
    vi.advanceTimersByTime(2000) // sondeo: el servidor dice expired
    await flush()
    boton('Otro código').click()
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c1')
    app.unmount()
    expect(cancelPairing).toHaveBeenCalledWith('c2')
  })

  it('un código anulado dice «anulado», no «caducado»', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    getPairing.mockResolvedValue({ ...codigo('c1'), state: 'cancelled' })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const { el } = mount()
    await flush()
    vi.advanceTimersByTime(2000)
    await flush()
    expect(el.textContent).toContain('anulado')
    expect(el.textContent).not.toContain('caducado')
  })

  it('a code burned by failed attempts says so and is not shown as cancelled by hand (#340)', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    getPairing.mockResolvedValue({ ...codigo('c1'), state: 'cancelled', burned: true })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const { el } = mount()
    await flush()
    vi.advanceTimersByTime(2000)
    await flush()
    const aviso = el.querySelector('[data-test="burned"]')?.textContent
    expect(aviso).toContain('falló el código')
    expect(aviso).toContain('/home/audit')
    expect(el.textContent).not.toContain('El código está anulado')
  })

  it('cambiar el permiso abre otro código y lo avisa', async () => {
    openPairing.mockResolvedValueOnce(codigo('c1')).mockResolvedValueOnce(codigo('c2'))
    const { el } = mount()
    await flush()
    const casilla = el.querySelector('input[type=checkbox]') as HTMLInputElement
    casilla.checked = true
    casilla.dispatchEvent(new Event('change'))
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c1')
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write', 'home:read'] })
    expect(toast).toHaveBeenCalledWith('ok', 'Código nuevo', expect.any(String))
  })

  it('«Puente de Home Assistant» pide tipo ha y su permiso; al quitarla, los pierde', async () => {
    openPairing.mockResolvedValueOnce(codigo('c1')).mockResolvedValueOnce(codigo('c2')).mockResolvedValueOnce(codigo('c3'))
    const { el } = mount()
    await flush()
    const casilla = [...el.querySelectorAll('label')].find((l) => l.textContent?.includes('Puente de Home Assistant'))!
      .querySelector('input') as HTMLInputElement
    casilla.checked = true
    casilla.dispatchEvent(new Event('change'))
    await flush()
    expect(openPairing).toHaveBeenLastCalledWith({
      client_type: 'ha',
      scopes: ['conversations:write', 'home:read', 'homeassistant:bridge', 'home:announce'],
    })
    casilla.checked = false
    casilla.dispatchEvent(new Event('change'))
    await flush()
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write'] })
  })

  describe('dirección para Home Assistant (#481)', () => {
    async function conPuente(rutas: AccessRoute[], mdns?: string) {
      getAccess.mockResolvedValue({ docker: false, routes: rutas })
      openPairing.mockResolvedValue(codigo('c1'))
      const m = mount()
      if (mdns) useLiveStore(m.pinia).state = { mdns: { state: mdns } } as GatewayState
      await flush()
      expect(m.el.querySelector('[data-test=direccion-ha]')).toBeNull() // sin la casilla, nada
      expect(getAccess).not.toHaveBeenCalled()
      const casilla = [...m.el.querySelectorAll('label')].find((l) => l.textContent?.includes('Puente de Home Assistant'))!
        .querySelector('input') as HTMLInputElement
      casilla.checked = true
      casilla.dispatchEvent(new Event('change'))
      await flush()
      return { ...m, texto: () => m.el.querySelector('[data-test=direccion-ha]')?.textContent?.replace(/\s+/g, ' ').trim(), casilla }
    }

    it('con HTTPS en la tailnet, enseña el ts.net sin la barra final y no la LAN ni Descubiertos', async () => {
      const { texto } = await conPuente(
        [via('tailscale_https', 'https://casa.tail1234.ts.net/', { status: 'ok', recommended: true }), via('lan', 'http://192.168.1.5:8004/')],
        'announced',
      )
      expect(texto()).toBe('Dirección en Home Assistant: https://casa.tail1234.ts.net.')
    })

    it('si la recomendada es la LAN y se anuncia por mDNS, añade «o búscalo en Descubiertos»', async () => {
      const { texto } = await conPuente([via('lan', 'http://192.168.1.5:8004/', { recommended: true })], 'announced')
      expect(texto()).toBe('Dirección en Home Assistant: http://192.168.1.5:8004 o búscalo en Descubiertos.')
    })

    it('la LAN sin anuncio mDNS no menciona Descubiertos', async () => {
      const { texto } = await conPuente([via('lan', 'http://192.168.1.5:8004/', { recommended: true })], 'off')
      expect(texto()).toBe('Dirección en Home Assistant: http://192.168.1.5:8004.')
    })

    it('sin vías recomendables o con una en conflicto, no da ninguna dirección', async () => {
      const { texto } = await conPuente([via('tailscale', 'https://casa.tail1234.ts.net:8004/', { status: 'conflict', recommended: true })])
      expect(texto()).toContain('Sin dirección recomendable')
      expect(texto()).not.toContain('ts.net')
    })

    it('al quitar la casilla desaparece, y si /system/access falla el código sigue a la vista', async () => {
      const { texto, casilla, el } = await conPuente([via('lan', 'http://192.168.1.5:8004/', { recommended: true })])
      expect(texto()).toContain('192.168.1.5')
      getAccess.mockRejectedValue(new ApiError('server', 500, 'x'))
      openPairing.mockResolvedValue(codigo('c2'))
      casilla.checked = false
      casilla.dispatchEvent(new Event('change'))
      await flush()
      expect(texto()).toBeUndefined()
      casilla.checked = true
      casilla.dispatchEvent(new Event('change'))
      await flush()
      expect(texto()).toContain('Sin dirección recomendable') // mismo aviso que la CLI cuando no se puede leer
      expect(el.querySelector('.codigo')!.textContent).toBe('123456')
    })

    it('salta una URL pública protegida (Cloudflare Access) aunque sea la recomendada', async () => {
      const { texto } = await conPuente([
        via('public', 'https://casa.example.com/', { status: 'protected', recommended: true }),
        via('tailscale_https', 'https://casa.tail1234.ts.net/', { status: 'ok' }),
      ])
      expect(texto()).toBe('Dirección en Home Assistant: https://casa.tail1234.ts.net.')
    })

    it('«Descubiertos» sigue al anuncio mDNS en vivo, no a su valor al abrir', async () => {
      const { texto, pinia } = await conPuente([via('lan', 'http://192.168.1.5:8004/', { recommended: true })], 'off')
      expect(texto()).toBe('Dirección en Home Assistant: http://192.168.1.5:8004.')
      useLiveStore(pinia).state = { mdns: { state: 'announced' } } as GatewayState
      await flush()
      expect(texto()).toBe('Dirección en Home Assistant: http://192.168.1.5:8004 o búscalo en Descubiertos.')
    })
  })

  it('con «Puente de Home Assistant» avisa de a qué Home Assistant sustituye, solo el del hogar', async () => {
    const puente = ['conversations:write', 'homeassistant:bridge']
    const c = (id: string, name: string, client_type: string, user_id: string | null = null, scopes = puente) =>
      ({ id, name, client_type, user_id, scopes }) as unknown as Awaited<ReturnType<typeof listClients>>[number]
    listClients.mockResolvedValue([
      c('a', 'Casa HA', 'ha'),
      c('e', 'Agente HA', 'ha', null, ['conversations:write']), // un `ha` sin puente no se retira
      c('b', 'Tele', 'screen'),
      c('d', 'HA de Ana', 'ha', 'u1'),
    ])
    openPairing.mockResolvedValue(codigo('c1'))
    const { el } = mount()
    await flush()
    const aviso = () => el.querySelector('[data-test=sustituye-ha]')?.textContent?.replace(/\s+/g, ' ').trim()
    expect(aviso()).toBeUndefined() // sin la casilla, nada
    const casilla = [...el.querySelectorAll('label')].find((l) => l.textContent?.includes('Puente de Home Assistant'))!
      .querySelector('input') as HTMLInputElement
    casilla.checked = true
    casilla.dispatchEvent(new Event('change'))
    await flush()
    expect(aviso()).toBe('Sustituye al Home Assistant emparejado ahora (Casa HA): dejará de conectar.')
    listClients.mockResolvedValue([])
  })

  it('«Controlar la casa» añade home:control a lo que concede el código; al quitarla, lo pierde (#464)', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    const { el } = mount()
    await flush()
    const casilla = (texto: string) =>
      [...el.querySelectorAll('label')].find((l) => l.textContent?.includes(texto))!.querySelector('input') as HTMLInputElement
    const marcar = async (texto: string, valor: boolean) => {
      casilla(texto).checked = valor
      casilla(texto).dispatchEvent(new Event('change'))
      await flush()
    }
    await marcar('Controlar la casa', true)
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write', 'home:control'] })
    expect(toast).toHaveBeenCalledWith('ok', 'Código nuevo', expect.any(String))
    await marcar('ver el hogar', true)
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write', 'home:read', 'home:control'] })
    await marcar('Puente de Home Assistant', true)
    expect(openPairing).toHaveBeenLastCalledWith({
      client_type: 'ha',
      scopes: ['conversations:write', 'home:read', 'homeassistant:bridge', 'home:announce', 'home:control'],
    })
    await marcar('Puente de Home Assistant', false)
    await marcar('ver el hogar', false)
    await marcar('Controlar la casa', false)
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write'] })
  })

  it('«Ofrece herramientas al agente» viene sin marcar: un código no concede tools:provide salvo que se marque (#480)', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    const { el } = mount()
    await flush()
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write'] })
    const casilla = [...el.querySelectorAll('label')].find((l) => l.textContent?.includes('Ofrece herramientas al agente'))!
      .querySelector('input') as HTMLInputElement
    expect(casilla.checked).toBe(false)
    casilla.checked = true
    casilla.dispatchEvent(new Event('change'))
    await flush()
    expect(openPairing).toHaveBeenLastCalledWith({ scopes: ['conversations:write', 'tools:provide'] })
    expect(toast).toHaveBeenCalledWith('ok', 'Código nuevo', expect.any(String))
  })

  it('el puente de Home Assistant no ofrece herramientas: la casilla se apaga', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    const { el } = mount()
    await flush()
    const casilla = (texto: string) =>
      [...el.querySelectorAll('label')].find((l) => l.textContent?.includes(texto))!.querySelector('input') as HTMLInputElement
    casilla('Ofrece herramientas al agente').checked = true
    casilla('Ofrece herramientas al agente').dispatchEvent(new Event('change'))
    await flush()
    casilla('Puente de Home Assistant').checked = true
    casilla('Puente de Home Assistant').dispatchEvent(new Event('change'))
    await flush()
    expect(casilla('Ofrece herramientas al agente').disabled).toBe(true)
    expect(JSON.stringify(openPairing.mock.lastCall)).not.toContain('tools:provide')
  })

  it('usado: no se anula', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    getPairing.mockResolvedValue({ ...codigo('c1'), state: 'used', client_id: 'x', client_name: 'Tele' })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const { app } = mount()
    await flush()
    vi.advanceTimersByTime(2000)
    await flush()
    app.unmount()
    expect(cancelPairing).not.toHaveBeenCalled()
  })

  it('un sondeo del código anterior que llega tarde no pisa el estado del nuevo', async () => {
    const viejo = pendiente<PairingOpened>()
    openPairing.mockResolvedValueOnce(codigo('c1')).mockResolvedValueOnce(codigo('c2'))
    getPairing.mockReturnValue(viejo.promise) // los sondeos de c1 se quedan en vuelo
    vi.useFakeTimers({ toFake: ['performance', 'setInterval', 'clearInterval'] })
    const { el, boton } = mount()
    await flush()
    vi.advanceTimersByTime(596_000) // aquí caduca c1
    await flush()
    boton('Otro código').click()
    await flush()
    expect(el.textContent).toContain('caduca en')
    viejo.resolve({ ...codigo('c1'), state: 'expired' })
    await flush()
    expect(el.textContent).toContain('caduca en') // sigue enseñando c2
  })

  it('si el DELETE da 404 porque ya se usó, avisa del emparejamiento aunque el panel esté cerrado', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    cancelPairing.mockRejectedValueOnce(new ApiError('not-found', 404, 'Pairing not found or not open'))
    getPairing.mockResolvedValue({ ...codigo('c1'), state: 'used', client_id: 'x', client_name: 'Tele' })
    const onEmparejado = vi.fn()
    const { boton } = mount(onEmparejado)
    await flush()
    boton('Cancelar').click()
    await flush()
    expect(toast).toHaveBeenCalledWith('ok', 'Tele ya habla con Fogar', expect.any(String))
    expect(listClients).toHaveBeenCalled()
  })

  it('si el DELETE de «Otro código» da 404 porque ya se usó, emite emparejado', async () => {
    openPairing.mockResolvedValue(codigo('c1'))
    getPairing.mockResolvedValueOnce({ ...codigo('c1'), state: 'expired' })
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const onEmparejado = vi.fn()
    const { boton } = mount(onEmparejado)
    await flush()
    vi.advanceTimersByTime(2000)
    await flush()
    cancelPairing.mockRejectedValueOnce(new ApiError('not-found', 404, 'x'))
    getPairing.mockResolvedValue({ ...codigo('c1'), state: 'used', client_id: 'x', client_name: 'Tele' })
    boton('Otro código').click()
    await flush()
    expect(onEmparejado).toHaveBeenCalledWith('x', 'Tele')
  })

  it('recargar o cerrar la pestaña anula el código con un DELETE keepalive (G-r6-1)', async () => {
    openPairing.mockResolvedValue(codigo('c9'))
    const { el, app } = mount()
    await flush()
    window.dispatchEvent(new Event('pagehide'))
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c9', true)
    expect(el.textContent).toContain('Otro código') // si vuelve de la caché del navegador
    app.unmount()
    // paneles de otros tests siguen montados: solo cuenta el de este
    expect(cancelPairing.mock.calls.filter(([id]) => id === 'c9')).toHaveLength(1)
  })

  it('con 5 códigos abiertos (409), «Anular los abiertos» los anula y abre otro (G-r6-1)', async () => {
    openPairing.mockRejectedValueOnce(new ApiError('conflict', 409, 'x')).mockResolvedValueOnce(codigo('c3'))
    listPairings.mockResolvedValue([codigo('c1'), codigo('c2')])
    const { el, boton } = mount()
    await flush()
    expect(el.textContent).toContain('Ya hay 5 códigos abiertos')
    boton('Anular los abiertos').click()
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c1')
    expect(cancelPairing).toHaveBeenCalledWith('c2')
    expect(openPairing).toHaveBeenCalledTimes(2)
    expect(el.textContent).toContain('caduca en')
  })

  it('sin 409, no ofrece anular los abiertos', async () => {
    openPairing.mockRejectedValueOnce(new ApiError('server', 500, 'x'))
    const { boton } = mount()
    await flush()
    expect(boton('Anular los abiertos')).toBeUndefined()
    expect(boton('Probar otra vez')).toBeDefined()
  })

  it('pagehide con el POST en vuelo anula el código cuando llega', async () => {
    const p = pendiente<PairingOpened>()
    openPairing.mockReturnValue(p.promise)
    mount()
    await flush()
    window.dispatchEvent(new Event('pagehide'))
    p.resolve(codigo('c8'))
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c8')
  })

  it('al volver de la caché con el código a medio abrir, abre otro y anula el que llegue tarde (G-r7-3)', async () => {
    const p = pendiente<PairingOpened>()
    openPairing.mockReturnValueOnce(p.promise).mockResolvedValueOnce(codigo('c7'))
    const { el } = mount()
    await flush()
    window.dispatchEvent(new Event('pagehide'))
    const vuelta = new Event('pageshow') as PageTransitionEvent
    Object.defineProperty(vuelta, 'persisted', { value: true })
    window.dispatchEvent(vuelta)
    await flush()
    p.resolve(codigo('c6'))
    await flush()
    expect(cancelPairing).toHaveBeenCalledWith('c6')
    expect(cancelPairing).not.toHaveBeenCalledWith('c7', expect.anything())
    expect(el.querySelector('.codigo')!.textContent).toBe('123456')
  })
})

describe('PanelEmparejar: el código se copia sin espacios', () => {
  it('seleccionarlo da solo las cifras y «Copiar» copia las seis', async () => {
    const writeText = vi.fn(() => Promise.resolve())
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
    openPairing.mockResolvedValue(codigo('c1'))
    const { el, boton, app } = mount()
    await flush()
    expect(el.querySelector('.codigo')!.textContent).toBe('123456')
    boton('Copiar').click()
    await flush()
    expect(writeText).toHaveBeenCalledWith('123456')
    expect(toast).toHaveBeenCalledWith('ok', 'Código copiado')
    app.unmount()
  })
})
