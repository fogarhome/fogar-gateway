import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import type { DeviceTools } from '@/api/types'
import HerramientasAparato from './HerramientasAparato.vue'

vi.mock('@/api/tools', () => ({ setToolEnabled: vi.fn() }))
const api = await import('@/api/tools')
const setToolEnabled = vi.mocked(api.setToolEnabled)

const flush = async () => {
  for (let i = 0; i < 5; i++) await nextTick()
}

function mount(tools: DeviceTools, admin = false, onUpdate?: (t: DeviceTools) => void) {
  const el = document.createElement('div')
  createApp({
    render: () => h(HerramientasAparato, { tools, clientId: 'tele', admin, 'onUpdate:tools': onUpdate }),
  }).mount(el)
  return el
}

const tools = (online: boolean): DeviceTools => ({
  family: 'tv',
  online,
  tools: [
    { name: 'tv_activity', confirm: false },
    { name: 'tv_power', confirm: true, enabled: false },
  ],
})

beforeEach(() => {
  vi.clearAllMocks()
  setToolEnabled.mockResolvedValue(undefined)
})

describe('HerramientasAparato', () => {
  it('lista la familia y sus herramientas, conectada', async () => {
    const el = mount(tools(true))
    await nextTick()
    expect(el.querySelector('h2')?.textContent).toBe('Herramientas para el agente')
    expect(el.textContent).toContain('tv')
    expect(el.textContent).toContain('Conectada')
    expect(el.textContent).not.toContain('Desconectada')
    expect([...el.querySelectorAll('li')].map((li) => li.textContent)).toEqual([
      expect.stringContaining('tv_activity'),
      expect.stringContaining('tv_power'),
    ])
  })

  it('desconectada: lo dice con texto', () => {
    expect(mount(tools(false)).textContent).toContain('Desconectada')
  })

  it('una herramienta que pide confirmación dice que no se ofrece', () => {
    const el = mount(tools(true))
    const li = [...el.querySelectorAll('li')].find((l) => l.textContent?.includes('tv_power'))!
    expect(li.textContent).toContain('pide confirmación')
    expect(el.querySelector('li')?.textContent).not.toContain('pide confirmación')
  })

  it('sin ser admin no hay interruptores, pero dice cuál está desactivada', () => {
    const el = mount(tools(true))
    expect(el.querySelector('input')).toBeNull()
    const li = [...el.querySelectorAll('li')].find((l) => l.textContent?.includes('tv_power'))!
    expect(li.textContent).toContain('desactivada por un admin')
  })

  it('un admin desactiva una herramienta: cambia cuando el gateway lo acepta', async () => {
    const updates: DeviceTools[] = []
    const el = mount(tools(true), true, (t) => updates.push(t))
    const [activa, apagada] = [...el.querySelectorAll('input[role="switch"]')] as HTMLInputElement[]
    expect(activa!.checked).toBe(true)
    expect(apagada!.checked).toBe(false)
    activa!.checked = false
    activa!.dispatchEvent(new Event('change'))
    expect(activa!.checked).toBe(true) // aún no: espera al gateway
    await flush()
    expect(setToolEnabled).toHaveBeenCalledWith('tele', 'tv_activity', false)
    expect(updates[0]!.tools[0]).toEqual({ name: 'tv_activity', confirm: false, enabled: false })
  })

  it('si el gateway no lo acepta, lo dice y no cambia nada', async () => {
    setToolEnabled.mockRejectedValue(new Error('texto que no sale'))
    const updates: DeviceTools[] = []
    const el = mount(tools(true), true, (t) => updates.push(t))
    const sw = el.querySelector('input[role="switch"]') as HTMLInputElement
    sw.checked = false
    sw.dispatchEvent(new Event('change'))
    await flush()
    expect(updates).toEqual([])
    expect(el.querySelector('[role="alert"]')?.textContent).toBe('No he podido guardarlo. Prueba otra vez.')
    expect(el.textContent).not.toContain('texto que no sale')
  })
})
