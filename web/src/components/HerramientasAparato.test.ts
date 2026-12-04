import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import type { DeviceTools } from '@/api/types'
import HerramientasAparato from './HerramientasAparato.vue'

function mount(tools: DeviceTools) {
  const el = document.createElement('div')
  createApp({ render: () => h(HerramientasAparato, { tools }) }).mount(el)
  return el
}

const tools = (online: boolean): DeviceTools => ({
  family: 'tv',
  online,
  tools: [
    { name: 'tv_activity', confirm: false },
    { name: 'tv_power', confirm: true },
  ],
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
})
