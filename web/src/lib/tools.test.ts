import { describe, expect, it } from 'vitest'
import type { ToolsState } from '@/api/types'
import { callOutcome, pluginStatus, profileError } from './tools'

const bloque = (p: Partial<ToolsState>): ToolsState => ({ status: 'ok', version: '0.1.0', families: { tv: ['tv_activity'] }, unknown_tools: [], devices: 1, ...p })

describe('pluginStatus', () => {
  it('missing: «Plugin Fogar no instalado»', () => {
    expect(pluginStatus(bloque({ status: 'missing', version: null, families: {} }))).toEqual({ tono: 'off', texto: 'Plugin Fogar no instalado' })
  })
  it('unknown y error', () => {
    expect(pluginStatus(bloque({ status: 'unknown' })).texto).toContain('Sin comprobar')
    expect(pluginStatus(bloque({ status: 'error' }))).toMatchObject({ tono: 'bad', texto: 'El plugin Fogar no responde bien' })
  })
  it('ok: versión, familias y aparatos', () => {
    expect(pluginStatus(bloque({}))).toEqual({ tono: 'ok', texto: 'Plugin Fogar v0.1.0 · familias: tv · 1 aparato' })
    expect(pluginStatus(bloque({ families: {}, devices: 2 })).texto).toBe('Plugin Fogar v0.1.0 · sin familias · 2 aparatos')
  })
  it('nombres desconocidos: aviso con los nombres', () => {
    const s = pluginStatus(bloque({ unknown_tools: ['tv_nueva'] }))
    expect(s.tono).toBe('warn')
    expect(s.texto).toContain('tv_nueva')
  })
})

describe('mensajes fijos', () => {
  it('profile_conflict tiene su mensaje y lo desconocido uno genérico', () => {
    expect(profileError('profile_conflict')).toBe('Esa persona ya tiene otro perfil de este tipo en el aparato. Desenlázalo antes.')
    expect(profileError('algo_raro')).toBe('No he podido guardarlo. Prueba otra vez.')
  })
  it('resultado de una llamada: conocido en español, desconocido tal cual', () => {
    expect(callOutcome('ok')).toBe('Hecha')
    expect(callOutcome('not_allowed')).toBe('No permitida')
    expect(callOutcome('nuevo_codigo')).toBe('nuevo_codigo')
  })
})
