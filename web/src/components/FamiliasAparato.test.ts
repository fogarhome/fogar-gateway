import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ApiError } from '@/api/http'
import type { ToolFamily } from '@/api/types'
import FamiliasAparato from './FamiliasAparato.vue'

vi.mock('@/api/tools', () => ({ getFamilies: vi.fn(), assignFamily: vi.fn() }))
const api = await import('@/api/tools')
const getFamilies = vi.mocked(api.getFamilies)
const assignFamily = vi.mocked(api.assignFamily)

const flush = async () => {
  for (let i = 0; i < 5; i++) await nextTick()
}
async function mount() {
  const el = document.createElement('div')
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: { render: () => null } }] })
  createApp({ render: () => h(FamiliasAparato, { clientId: 'tele' }) }).use(router).mount(el)
  await flush()
  return el
}
const tv = (f: Partial<ToolFamily>): ToolFamily => ({ family: 'tv', device_id: null, assigned: false, ...f })
const botones = (el: HTMLElement) => [...el.querySelectorAll('button')].map((b) => b.textContent?.trim())

beforeEach(() => {
  vi.clearAllMocks()
  assignFamily.mockResolvedValue(tv({}))
})

describe('FamiliasAparato', () => {
  it('sin aparato: se la puede dar a este aparato', async () => {
    getFamilies.mockResolvedValue([tv({})])
    const el = await mount()
    expect(el.querySelector('h2')?.textContent).toBe('Familias del hogar')
    expect(el.textContent).toContain('Sin aparato')
    expect(el.textContent).toContain('hasta que un admin se la dé a uno') // qué es «Dejarla libre»
    expect(el.textContent).toContain('sus herramientas empiezan activadas') // interruptores por aparato
    expect(botones(el)).toEqual(['Dársela a este aparato'])
    el.querySelector('button')!.click()
    await flush()
    expect(assignFamily).toHaveBeenCalledWith('tv', 'tele')
    expect(getFamilies).toHaveBeenCalledTimes(2) // relee lo guardado
  })

  it('de otro aparato: enlaza a él y ofrece quitársela', async () => {
    getFamilies.mockResolvedValue([tv({ device_id: 'sala', assigned: true })])
    const el = await mount()
    expect(el.textContent).toContain('La tiene otro aparato')
    expect(el.querySelector('a')?.getAttribute('href')).toBe('/clientes/sala')
    expect(botones(el)).toEqual(['Dársela a este aparato'])
  })

  it('suya por un admin: solo dejarla libre', async () => {
    getFamilies.mockResolvedValue([tv({ device_id: 'tele', assigned: true })])
    const el = await mount()
    expect(el.textContent).toContain('la asignó un admin')
    expect(botones(el)).toEqual(['Dejarla libre'])
    el.querySelector('button')!.click()
    await flush()
    expect(assignFamily).toHaveBeenCalledWith('tv', null)
  })

  it('suya por llegar primero: se puede fijar o dejar libre', async () => {
    getFamilies.mockResolvedValue([tv({ device_id: 'tele' })])
    const el = await mount()
    expect(el.textContent).toContain('fue el primero')
    expect(botones(el)).toEqual(['Dársela a este aparato', 'Dejarla libre'])
  })

  it('si uno de los aparatos puede más que tú, lo dice', async () => {
    getFamilies.mockResolvedValue([tv({})])
    assignFamily.mockRejectedValue(new ApiError('forbidden', 403, 'beyond_you'))
    const el = await mount()
    el.querySelector('button')!.click()
    await flush()
    expect(el.querySelector('[role="alert"]')?.textContent).toContain('Puede algo que tú no')
  })

  it('un fallo se dice con un texto fijo', async () => {
    getFamilies.mockResolvedValue([tv({})])
    assignFamily.mockRejectedValue(new Error('texto que no sale'))
    const el = await mount()
    el.querySelector('button')!.click()
    await flush()
    expect(el.querySelector('[role="alert"]')?.textContent).toBe('No he podido guardarlo. Prueba otra vez.')
    expect(el.textContent).not.toContain('texto que no sale')
  })
})
