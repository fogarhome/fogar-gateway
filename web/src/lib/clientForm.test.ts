import { describe, expect, it } from 'vitest'
import type { ClientResponse } from '@/api/types'
import { diff, toForm, validate } from './clientForm'

const cliente: ClientResponse = {
  id: 'c1',
  name: 'Tele del salón',
  key_fp: '3fa91c0e',
  is_active: true,
  client_type: 'screen',
  default_agent: null,
  allowed_agents: null,
  created_at: '2026-11-03T10:00:00',
  stt_language: 'es',
  stt_vad_thold: 0,
  tts_voice: 'af_heart',
  tts_speed: 1,
  output_mode: ['audio', 'text'],
  silence_timeout_s: 2,
  push_enabled: true,
  tool_calls_enabled: false,
}

describe('clientForm', () => {
  it('sin cambios no manda nada', () => {
    expect(diff(cliente, toForm(cliente))).toEqual({})
  })
  it('manda solo lo cambiado, con comas decimales y vacíos a null', () => {
    const f = { ...toForm(cliente), name: ' Tele ', tts_speed: '1,5', output_mode: ['text' as const], default_agent: '' }
    expect(diff(cliente, f)).toEqual({ name: 'Tele', tts_speed: 1.5, output_mode: ['text'] })
  })
  it('valida como el gateway', () => {
    const f = { ...toForm(cliente), name: '', output_mode: [], tts_speed: '0', silence_timeout_s: '0' }
    expect(Object.keys(validate(f)).sort()).toEqual(['name', 'silence_timeout_s', 'tts_speed'])
  })
  it('sin formatos marcados manda null (los dice el aparato)', () => {
    expect(diff(cliente, { ...toForm(cliente), output_mode: [] })).toEqual({ output_mode: null })
  })
  it('el agente por defecto tiene que estar entre los permitidos', () => {
    const f = { ...toForm(cliente), default_agent: 'casa', allowed_agents: 'main, otro' }
    expect(validate(f).default_agent).toBeDefined()
    expect(validate({ ...f, allowed_agents: 'main, casa' }).default_agent).toBeUndefined()
  })
  it('el PATCH solo lleva el puente y home:announce si el tipo es ha', () => {
    const ha = { ...cliente, client_type: 'ha' as const, scopes: ['conversations:write', 'homeassistant:bridge', 'home:announce'] }
    expect(diff(ha, { ...toForm(ha), home_control: true })).toEqual({ scopes: [...ha.scopes, 'home:control'] })
    // Cambia a otro tipo en el mismo formulario: el gateway rechazaría el puente en un screen.
    expect(diff(ha, { ...toForm(ha), client_type: 'screen', home_control: true })).toEqual({
      client_type: 'screen',
      scopes: ['conversations:write', 'home:control'],
    })
  })
  it('«Controlar la casa» añade o quita home:control de los scopes, sin tocar los demás (#464)', () => {
    const conScopes = { ...cliente, scopes: ['conversations:read', 'conversations:write', 'home:read'] }
    expect(toForm(conScopes).home_control).toBe(false)
    expect(diff(conScopes, toForm(conScopes))).toEqual({})
    expect(diff(conScopes, { ...toForm(conScopes), home_control: true })).toEqual({
      scopes: ['conversations:read', 'conversations:write', 'home:read', 'home:control'],
    })
    const conControl = { ...cliente, scopes: ['conversations:write', 'home:control'] }
    expect(toForm(conControl).home_control).toBe(true)
    expect(diff(conControl, { ...toForm(conControl), home_control: false })).toEqual({ scopes: ['conversations:write'] })
    // Un gateway que no manda scopes: sin la casilla marcada no se manda nada.
    expect(toForm(cliente).home_control).toBe(false)
    expect(diff(cliente, toForm(cliente))).toEqual({})
  })
  it('«Ofrece herramientas al agente» añade o quita tools:provide sin tocar los demás scopes (#480)', () => {
    const conControl = { ...cliente, scopes: ['conversations:write', 'home:control'] }
    expect(toForm(conControl).tools_provide).toBe(false)
    expect(diff(conControl, { ...toForm(conControl), tools_provide: true })).toEqual({
      scopes: ['conversations:write', 'home:control', 'tools:provide'],
    })
    const conHerramientas = { ...cliente, scopes: ['conversations:write', 'tools:provide', 'home:control'] }
    expect(toForm(conHerramientas).tools_provide).toBe(true)
    expect(diff(conHerramientas, { ...toForm(conHerramientas), tools_provide: false })).toEqual({
      scopes: ['conversations:write', 'home:control'],
    })
    // Los dos a la vez: los scopes salen una sola vez.
    expect(diff(conControl, { ...toForm(conControl), home_control: false, tools_provide: true })).toEqual({
      scopes: ['conversations:write', 'tools:provide'],
    })
  })
})
