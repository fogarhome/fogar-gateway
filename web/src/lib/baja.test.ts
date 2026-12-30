import { describe, expect, it } from 'vitest'
import type { AgentRow } from '@/api/types'
import { enMarcha, estadoBaja } from './agentePropio'
import { nombrador } from './agentes'
import { finDePlazo, porQueSeQueda, seBorra } from './baja'

const local = (mes: number, dia: number, hora = 12) => new Date(2027, mes - 1, dia, hora)

describe('cuándo se borra', () => {
  const fin = local(1, 29).toISOString()
  it.each([
    [local(1, 2), 'Se borra el 29 de enero'],
    [local(1, 21, 23), 'Se borra el 29 de enero'],
    [local(1, 22, 23), 'Se borra en 7 días'],
    [local(1, 26, 1), 'Se borra en 3 días'],
    [local(1, 28, 23), 'Se borra mañana'], // faltan 13 horas, pero es mañana
    [local(1, 29, 8), 'Se borra hoy'],
    [local(1, 29, 12), 'Borrándose…'],
    [local(2, 3), 'Borrándose…'],
  ])('%s → %s', (ahora, texto) => expect(seBorra(fin, ahora)).toBe(texto))

  it('una fecha sin zona es UTC, y el cambio de hora no quita un día', () => {
    expect(seBorra('2027-01-29T12:00:00', new Date('2027-01-29T11:59:00Z'))).not.toBe('Borrándose…')
    expect(seBorra(local(3, 30).toISOString(), local(3, 27))).toBe('Se borra en 3 días')
  })
  it('lo que se quita hoy se guarda 30 días', () => expect(finDePlazo(new Date(2026, 11, 30, 12))).toBe('29 de enero'))
})

it('solo se vuelve a mirar mientras queda algo por quitar y no ha vencido', () => {
  const a = (reason: string | null) => ({ state: 'pending' as const, reason })
  const luego = new Date(Date.now() + 86_400_000).toISOString()
  expect(enMarcha(a('removing'), luego)).toBe(true)
  expect(enMarcha(a('removing'), new Date(Date.now() - 1000).toISOString())).toBe(false)
  for (const r of ['removed', 'workspace_changed', 'name_taken', 'erasing', null]) expect(enMarcha(a(r), luego)).toBe(false)
  expect(enMarcha(a(null))).toBe(true)
})

it('dice qué hacer antes de eliminarlo, y qué falta después', () => {
  expect(porQueSeQueda({ reason: 'agent_of_home', name: null }, 'common')).toBe('Es el agente de la casa. Aún no se puede cambiar desde aquí.')
  expect(porQueSeQueda({ reason: 'agent_only_of_person', name: 'Eva' }, 'common')).toBe('Es el único que tiene Eva. Dale otro antes en Personas.')
  expect(porQueSeQueda({ reason: 'agent_only_of_person', name: 'Mar' }, 'own')).toBe('Es el único que tiene Mar. Añade antes a Mar a uno común, aquí en Agentes.')
  expect(porQueSeQueda({ reason: 'agent_only_of_device', name: 'Cocina' }, 'common')).toContain('«Cocina»')
  for (const reason of ['removed', 'name_taken', 'erasing']) expect(estadoBaja({ state: 'pending', reason })).toBeNull()
  expect(estadoBaja({ state: 'pending', reason: 'workspace_changed' })?.texto).toContain('Fogar no lo toca')
})

it('uno eliminado se nombra como tal, salvo el que se fue con su persona', () => {
  const a = (id: string, x: Partial<AgentRow>) => ({ id, name: id, ...x }) as AgentRow
  const de = nombrador([a('viajes', { purge_at: 'x' }), a('joan', { purge_at: 'x', with_person: true })])
  expect([de('viajes'), de('joan')]).toEqual(['viajes (eliminado)', 'joan'])
})
