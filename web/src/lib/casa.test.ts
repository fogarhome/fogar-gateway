import { describe, expect, it } from 'vitest'
import type { HaEntity, HaSnapshot, HaSummary } from '@/api/types'
import { accionLegible, actionError, agrupar, aplicarEstado, controlsFor, denyLabel, estadoLegible, filtrar, firmaControl, haRejection, porNombre, resultadoLegible, statusLabel, textoCabecera } from './casa'

function ent(entity_id: string, extra: Partial<HaEntity> = {}): HaEntity {
  return {
    entity_id,
    name: entity_id.split('.')[1]!,
    domain: entity_id.split('.')[0]!,
    device_class: null,
    area_id: null,
    device_id: null,
    labels: [],
    state: 'off',
    last_changed: null,
    attributes: {},
    exposed: false,
    hidden: false,
    entity_category: null,
    ...extra,
  }
}

const snap: HaSnapshot = {
  type: 'snapshot',
  as_of: '2026-11-30T10:00:00Z',
  floors: [
    { floor_id: 'f2', name: 'Arriba', level: 1, icon: null },
    { floor_id: 'f1', name: 'Abajo', level: 0, icon: null },
  ],
  areas: [
    { area_id: 'salon', name: 'Salón', floor_id: 'f1', icon: null },
    { area_id: 'cocina', name: 'Cocina', floor_id: 'f1', icon: null },
    { area_id: 'dorm', name: 'Dormitorio', floor_id: 'f2', icon: null },
    { area_id: 'garaje', name: 'Garaje', floor_id: null, icon: null },
  ],
  devices: [],
  labels: [],
  entities: [
    ent('light.zeta', { area_id: 'salon', name: 'Zeta' }),
    ent('light.alfa', { area_id: 'salon', name: 'Alfa' }),
    ent('switch.cafetera', { area_id: 'cocina', name: 'Cafetera' }),
    ent('light.cama', { area_id: 'dorm', name: 'Cama' }),
    ent('light.puerta', { area_id: 'garaje', name: 'Puerta' }),
    ent('sensor.suelta', { name: 'Suelta' }),
    ent('light.oculta', { area_id: 'salon', name: 'Oculta', hidden: true }),
  ],
}

describe('agrupar', () => {
  it('ordena plantas por nivel, áreas y entidades por nombre, y deja Sin planta y Sin área al final', () => {
    const plantas = agrupar(snap)
    expect(plantas.map((p) => p.nombre)).toEqual(['Abajo', 'Arriba', 'Sin planta'])
    expect(plantas[0]!.areas.map((a) => a.nombre)).toEqual(['Cocina', 'Salón'])
    expect(plantas[0]!.areas[1]!.entidades.map((e) => e.name)).toEqual(['Alfa', 'Zeta'])
    expect(plantas[2]!.areas.map((a) => a.nombre)).toEqual(['Garaje', 'Sin área'])
    expect(plantas[2]!.areas[1]!.entidades.map((e) => e.entity_id)).toEqual(['sensor.suelta'])
  })

  it('deja fuera las ocultas y las áreas que se quedan vacías', () => {
    const todas = agrupar(snap).flatMap((p) => p.areas.flatMap((a) => a.entidades.map((e) => e.entity_id)))
    expect(todas).not.toContain('light.oculta')
    const sinVacias = agrupar({ ...snap, entities: [ent('light.x', { area_id: 'salon' })] })
    expect(sinVacias).toHaveLength(1)
    expect(sinVacias[0]!.areas.map((a) => a.nombre)).toEqual(['Salón'])
  })

  it('una entidad de un dispositivo sin área propia hereda el área del dispositivo', () => {
    const s = {
      ...snap,
      devices: [{ id: 'd1', name: 'D', area_id: 'cocina', manufacturer: null, model: null }],
      entities: [ent('light.hereda', { device_id: 'd1' })],
    }
    expect(agrupar(s)[0]!.areas[0]!.nombre).toBe('Cocina')
  })
})

describe('porNombre', () => {
  // The shared collator must keep the order of localeCompare(b, 'es', { sensitivity: 'base' }).
  const nombres = ['Ñandú', 'nube', 'Nube 10', 'Nube 2', 'ático', 'Azul', 'árbol', 'Árbol', 'cocina', 'Cocina', 'Çedilla', 'zeta', 'Zócalo', 'pingüino', 'Pinguino', 'luz_3', 'Luz 3', '', 'sensor.x', '💡 Lámpara']

  it('ordena igual que localeCompare en español sin distinguir mayúsculas ni tildes', () => {
    const esperado = [...nombres].sort((a, b) => a.localeCompare(b, 'es', { sensitivity: 'base' }))
    expect([...nombres].sort(porNombre)).toEqual(esperado)
    for (const a of nombres) for (const b of nombres) expect(Math.sign(porNombre(a, b))).toBe(Math.sign(a.localeCompare(b, 'es', { sensitivity: 'base' })))
  })

  it('pone la ñ después de la n y trata tildes y mayúsculas como la misma letra', () => {
    expect(['Ñandú', 'Nube', 'Oso'].sort(porNombre)).toEqual(['Nube', 'Ñandú', 'Oso'])
    expect(porNombre('Árbol', 'arbol')).toBe(0)
  })
})

describe('filtrar', () => {
  const plantas = agrupar(snap)
  const ids = (p: ReturnType<typeof agrupar>) => p.flatMap((x) => x.areas.flatMap((a) => a.entidades.map((e) => e.entity_id)))

  it('busca en nombre y entity_id, sin mayúsculas ni acentos', () => {
    expect(ids(filtrar(plantas, 'CAFETERA', ''))).toEqual(['switch.cafetera'])
    expect(ids(filtrar(plantas, 'light.cama', ''))).toEqual(['light.cama'])
    const s = { ...snap, entities: [ent('light.x', { name: 'Lámpara del salón', area_id: 'salon' })] }
    expect(ids(filtrar(agrupar(s), 'LÁMPARA del Salón', ''))).toEqual(['light.x'])
  })

  it('filtra por dominio y quita lo que queda vacío', () => {
    const r = filtrar(plantas, '', 'switch')
    expect(ids(r)).toEqual(['switch.cafetera'])
    expect(r).toHaveLength(1)
    expect(r[0]!.areas).toHaveLength(1)
  })

  it('sin texto ni dominio devuelve todo', () => {
    expect(filtrar(plantas, '  ', '')).toEqual(plantas)
  })
})

describe('aplicarEstado', () => {
  it('cambia estado y atributos sin mutar el original', () => {
    const next = aplicarEstado(snap, { type: 'state', entity_id: 'light.alfa', state: 'on', last_changed: 'x', attributes: { brightness: 3 } })
    expect(next.entities.find((e) => e.entity_id === 'light.alfa')).toMatchObject({ state: 'on', last_changed: 'x', attributes: { brightness: 3 } })
    expect(snap.entities.find((e) => e.entity_id === 'light.alfa')?.state).toBe('off')
    expect(next).not.toBe(snap)
  })

  it('removed quita la entidad', () => {
    const next = aplicarEstado(snap, { type: 'state', entity_id: 'light.alfa', removed: true })
    expect(next.entities.some((e) => e.entity_id === 'light.alfa')).toBe(false)
    expect(snap.entities.some((e) => e.entity_id === 'light.alfa')).toBe(true)
  })

  it('una entidad desconocida deja el snapshot como estaba', () => {
    expect(aplicarEstado(snap, { type: 'state', entity_id: 'light.nueva', state: 'on' })).toBe(snap)
  })
})

describe('firmaControl', () => {
  it('cambia con lo que decide los controles, también dónde está (reglas de la casa por habitación o aparato)', () => {
    const base = ent('light.alfa', { area_id: 'salon', device_id: 'd1' })
    expect(firmaControl({ ...base, state: 'on', last_changed: 'x' })).toBe(firmaControl(base))
    for (const cambio of [{ area_id: 'cocina' }, { device_id: 'd2' }, { exposed: true }, { device_class: 'garage' }]) {
      expect(firmaControl({ ...base, ...cambio })).not.toBe(firmaControl(base))
    }
  })
})

describe('estadoLegible', () => {
  it('traduce los estados comunes', () => {
    expect(estadoLegible(ent('light.a', { state: 'on' }))).toBe('Encendido')
    expect(estadoLegible(ent('light.a', { state: 'off' }))).toBe('Apagado')
    expect(estadoLegible(ent('light.a', { state: 'unavailable' }))).toBe('No disponible')
    expect(estadoLegible(ent('light.a', { state: 'unknown' }))).toBe('Desconocido')
  })
  it('con unidad, valor y unidad; si no, el estado tal cual', () => {
    expect(estadoLegible(ent('sensor.t', { state: '21.5', attributes: { unit_of_measurement: '°C' } }))).toBe('21.5 °C')
    expect(estadoLegible(ent('climate.c', { state: 'heat' }))).toBe('heat')
  })
  it('sin estado (entidad solo en el registro): «Sin estado»', () => {
    expect(estadoLegible(ent('sensor.r', { state: null, attributes: { unit_of_measurement: '°C' } }))).toBe('Sin estado')
  })
})

describe('textoCabecera', () => {
  const base: HaSummary = { type: 'status', status: 'ready', ha_version: '2026.11.2', synced_at: null, counts: { floors: 1, areas: 4, devices: 5, entities: 7 } }
  it('un texto distinto para cada estado', () => {
    const textos = (['disconnected', 'syncing', 'ready', 'unavailable', 'auth_invalid'] as const).map((status) => textoCabecera({ ...base, status }, false))
    expect(new Set(textos).size).toBe(5)
    expect(textoCabecera({ ...base, status: 'auth_invalid' }, true)).toBe('Home Assistant rechazó al usuario Fogar')
    expect(textoCabecera({ ...base, status: 'ready' }, true)).toContain('7 entidades')
  })
  it('sin túnel: desconectado con el puente conectado', () => {
    const conPuente = textoCabecera({ ...base, status: 'disconnected' }, true)
    const sinPuente = textoCabecera({ ...base, status: 'disconnected' }, false)
    expect(conPuente).toContain('túnel')
    expect(sinPuente).not.toBe(conPuente)
  })
  it('sin resumen todavía, conectando', () => {
    expect(textoCabecera(null, false)).toBe('Conectando…')
  })
})

describe('control (#464)', () => {
  it('controlsFor: los controles de una entidad, o ninguno', () => {
    const controles = { 'light.salon': [{ action: 'turn_on', level: 'everyday' as const, decision: 'allow' as const, reason: null }] }
    expect(controlsFor('light.salon', controles)).toBe(controles['light.salon'])
    expect(controlsFor('sensor.temp', controles)).toEqual([])
    expect(controlsFor('toString', controles)).toEqual([])
  })

  it('haRejection: con not_allowed dice dónde se expone a Assist, sin darlo por seguro', () => {
    expect(haRejection('not_allowed')).toContain('expuesta a Assist')
    expect(haRejection('not_allowed')).toContain('Asistentes de voz')
    expect(haRejection('not_allowed')).toContain('aún no admite')
    expect(haRejection(null)).toBe(actionError('ha_action_failed'))
    expect(haRejection('otro_codigo')).toBe(actionError('ha_action_failed'))
  })

  it('denyLabel: un motivo corto por cada razón', () => {
    expect(denyLabel('delicate_requires_admin')).toBe('Solo admins')
    expect(denyLabel('not_exposed')).toBe('No expuesta a Assist')
    expect(denyLabel('entity_blocked')).toBe('Bloqueada')
    expect(denyLabel('policy_error')).toBe('Sin permiso')
    expect(denyLabel('missing_scope')).toBe('Sin permiso')
    expect(denyLabel(null)).toBe('Sin permiso')
    expect(denyLabel('toString')).toBe('Sin permiso')
  })

  it('actionError: un mensaje fijo y distinto por cada código de la tabla', () => {
    const codigos = ['missing_scope', 'ha_unavailable', 'entity_not_found', 'unsupported_action', 'invalid_params', 'action_not_allowed', 'confirmation_required', 'ha_timeout', 'ha_action_failed', 'network']
    const textos = codigos.map(actionError)
    expect(new Set(textos).size).toBe(codigos.length)
    const generico = actionError('lo_que_sea')
    expect(textos).not.toContain(generico)
    expect(actionError('constructor')).toBe(generico)
    expect(actionError('ha_unavailable')).toBe('Home Assistant no está disponible ahora.')
    expect(actionError('ha_timeout')).toBe('Home Assistant no ha contestado a tiempo.')
  })

  it('statusLabel y la cabecera: cortado desde Home Assistant', () => {
    expect(statusLabel('disabled')).toBe('Cortado desde Home Assistant')
    const resumen: HaSummary = { type: 'status', status: 'disabled', ha_version: null, synced_at: null, counts: { floors: 0, areas: 0, devices: 0, entities: 0 } }
    expect(textoCabecera(resumen, true)).toBe('Cortado desde Home Assistant')
    expect(textoCabecera(resumen, false)).toBe('Cortado desde Home Assistant')
    expect(statusLabel('auth_invalid')).toBe('Home Assistant rechazó al usuario Fogar')
  })

  it('accionLegible: el verbo de cada acción, según el dominio', () => {
    expect(accionLegible('lock', 'unlock')).toBe('Abrir')
    expect(accionLegible('lock', 'lock')).toBe('Cerrar')
    expect(accionLegible('cover', 'open_cover')).toBe('Abrir')
    expect(accionLegible('light', 'turn_on')).toBe('Encender')
    expect(accionLegible('scene', 'turn_on')).toBe('Activar')
    expect(accionLegible('script', 'turn_on')).toBe('Ejecutar')
    expect(accionLegible('button', 'press')).toBe('Pulsar')
    expect(accionLegible('alarm_control_panel', 'alarm_disarm')).toBe('Desarmar')
    expect(accionLegible('vacuum', 'return_to_base')).toBe('Volver a la base')
    expect(accionLegible('vacuum', 'start')).toBe('Iniciar')
    expect(accionLegible('x', 'accion_rara')).toBe('accion_rara')
  })

  it('resultadoLegible: cada salida del registro', () => {
    const salidas = ['ok', 'denied', 'confirmation_required', 'ha_timeout', 'ha_action_failed', 'ha_unavailable', 'invalid']
    expect(new Set(salidas.map(resultadoLegible)).size).toBe(salidas.length)
    expect(resultadoLegible('ok')).toBe('Hecho')
    expect(resultadoLegible('otra')).toBe('otra')
  })
})
