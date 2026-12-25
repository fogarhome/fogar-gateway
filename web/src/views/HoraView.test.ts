import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { type App, createApp, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import HoraView from './HoraView.vue'

vi.mock('@/api/admin', () => ({ getHome: vi.fn(), updateHome: vi.fn() }))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const { getHome, updateHome } = vi.mocked(await import('@/api/admin'))
const { toast } = vi.mocked(await import('@/lib/toasts'))

const casa = (timezone: string | null) => ({ id: 'home', name: 'Casa', agent: null, timezone })
let app: App | undefined

async function flush(): Promise<void> {
  for (let i = 0; i < 6; i++) await nextTick()
}
async function montar() {
  const el = document.createElement('div')
  app = createApp(HoraView)
  app.component('RouterLink', { template: '<a><slot /></a>' })
  app.mount(el)
  await flush()
  return {
    el,
    select: el.querySelector('select') as HTMLSelectElement,
    boton: el.querySelector('button[type="submit"]') as HTMLButtonElement,
  }
}
async function elegir(select: HTMLSelectElement, zona: string): Promise<void> {
  select.value = zona
  select.dispatchEvent(new Event('change'))
  await flush()
}
async function enviar(el: HTMLElement): Promise<void> {
  el.querySelector('form')?.dispatchEvent(new Event('submit', { cancelable: true }))
  await flush()
}

beforeEach(() => {
  const real = Intl.DateTimeFormat.prototype.resolvedOptions
  vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockImplementation(function (this: Intl.DateTimeFormat) {
    return { ...real.call(this), timeZone: 'Europe/Madrid' }
  })
})
afterEach(() => {
  app?.unmount()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

describe('Ajustes → Hora', () => {
  it('sin zona guardada propone la del navegador, lo dice y no la guarda sola', async () => {
    getHome.mockResolvedValue(casa(null))
    updateHome.mockResolvedValue(casa('Europe/Madrid'))
    const { el, select, boton } = await montar()
    expect(select.value).toBe('Europe/Madrid')
    expect(el.textContent).toContain('Aún no hay ninguna guardada')
    expect(updateHome).not.toHaveBeenCalled()
    expect(boton.disabled).toBe(false)
    await enviar(el)
    expect(updateHome).toHaveBeenCalledWith({ timezone: 'Europe/Madrid' })
    expect(toast).toHaveBeenCalledWith('ok', 'Zona horaria guardada')
    expect(el.textContent).not.toContain('Aún no hay ninguna guardada')
    expect(boton.disabled).toBe(true)
  })

  it('enseña la guardada aunque el navegador no la liste, y manda la elegida', async () => {
    getHome.mockResolvedValue(casa('Etc/GMT+12'))
    updateHome.mockResolvedValue(casa('America/Bogota'))
    const { el, select, boton } = await montar()
    expect(select.value).toBe('Etc/GMT+12')
    expect(boton.disabled).toBe(true)
    await elegir(select, 'America/Bogota')
    await enviar(el)
    expect(updateHome).toHaveBeenCalledWith({ timezone: 'America/Bogota' })
  })

  it('si el gateway no la acepta, lo explica y conserva lo elegido', async () => {
    getHome.mockResolvedValue(casa('Europe/Madrid'))
    updateHome.mockRejectedValue(new ApiError('invalid', 422, 'invalid_timezone'))
    const { el, select } = await montar()
    await elegir(select, 'America/Bogota')
    await enviar(el)
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido guardarla', expect.stringContaining('no conoce esa zona'))
    expect(select.value).toBe('America/Bogota')
  })

  it('un fallo al leer no propone nada: solo reintentar', async () => {
    getHome.mockRejectedValueOnce(new Error('x')).mockResolvedValue(casa('Europe/Madrid'))
    const { el, select } = await montar()
    expect(select).toBeNull()
    el.querySelector('button')?.click()
    await flush()
    expect(el.querySelector('select')?.value).toBe('Europe/Madrid')
  })
})
