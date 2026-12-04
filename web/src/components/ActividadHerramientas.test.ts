import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import type { ToolCallRow } from '@/api/types'
import ActividadHerramientas from './ActividadHerramientas.vue'

vi.mock('@/api/tools', () => ({ getToolCalls: vi.fn(), CALLS_PAGE: 2 }))
const getToolCalls = vi.mocked((await import('@/api/tools')).getToolCalls)

const fila = (id: number, p: Partial<ToolCallRow> = {}): ToolCallRow => ({
  id,
  at: '2026-12-03T10:00:00Z',
  conversation_id: 'c',
  tool: 'tv_netflix',
  outcome: 'ok',
  ms: 120,
  device: { id: 'd1', name: 'Tele del salón' },
  user: { id: 'u1', name: 'Sito' },
  ...p,
})

const flush = async () => {
  for (let i = 0; i < 5; i++) await nextTick()
}
async function mount() {
  const el = document.createElement('div')
  createApp({ render: () => h(ActividadHerramientas) }).mount(el)
  await flush()
  return el
}

beforeEach(() => vi.clearAllMocks())

describe('ActividadHerramientas', () => {
  it('sin llamadas explica qué se apunta', async () => {
    getToolCalls.mockResolvedValue([])
    const el = await mount()
    expect(el.querySelector('h2')?.textContent).toBe('Actividad de herramientas')
    expect(el.textContent).toContain('Aquí se apunta cada herramienta')
  })

  it('cada fila: herramienta, aparato, persona, resultado y duración; un fallo con texto', async () => {
    getToolCalls.mockResolvedValue([fila(2), fila(1, { outcome: 'not_allowed', user: null, device: null })])
    const el = await mount()
    const filas = [...el.querySelectorAll('li')].map((li) => li.textContent ?? '')
    expect(filas[0]).toContain('tv_netflix')
    expect(filas[0]).toContain('Tele del salón · Sito')
    expect(filas[0]).toContain('Hecha')
    expect(filas[0]).toContain('120 ms')
    expect(filas[1]).toContain('aparato borrado')
    expect(filas[1]).toContain('No permitida')
  })

  it('«Ver más» pide la página anterior al último id y no repite filas', async () => {
    getToolCalls.mockResolvedValueOnce([fila(3), fila(2)]).mockResolvedValueOnce([fila(2), fila(1)])
    const el = await mount()
    ;(el.querySelector('button') as HTMLButtonElement).click()
    await flush()
    expect(getToolCalls).toHaveBeenLastCalledWith(2)
    expect(el.querySelectorAll('li')).toHaveLength(3)
    expect(el.querySelector('button')).not.toBeNull() // la página llegó llena: puede haber más
    getToolCalls.mockResolvedValueOnce([fila(1)])
    ;(el.querySelector('button') as HTMLButtonElement).click()
    await flush()
    expect(getToolCalls).toHaveBeenLastCalledWith(1)
    expect(el.querySelector('button')).toBeNull() // media página: no hay más
  })

  it('si la carga falla lo dice, no deja creer que no hay actividad', async () => {
    getToolCalls.mockRejectedValue(new Error('boom'))
    const el = await mount()
    expect(el.querySelector('[role="alert"]')?.textContent).toBe('No he podido leer la actividad. Prueba otra vez.')
    expect(el.textContent).not.toContain('Aquí se apunta cada herramienta')
  })

  it('si falla «Ver más», lo dice y conserva las filas y el botón', async () => {
    getToolCalls.mockResolvedValueOnce([fila(3), fila(2)]).mockRejectedValueOnce(new Error('boom'))
    const el = await mount()
    ;(el.querySelector('button') as HTMLButtonElement).click()
    await flush()
    expect(el.querySelector('[role="alert"]')).not.toBeNull()
    expect(el.querySelectorAll('li')).toHaveLength(2)
    expect(el.querySelector('button')).not.toBeNull()
  })
})
