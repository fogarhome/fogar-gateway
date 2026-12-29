import type { HaArea, HaControl, HaControls, HaEntity, HaPolicyMode, HaSnapshot, HaStateEvent, HaStatus, HaSummary } from '@/api/types'

// La casa de Home Assistant, lista para pintar (#462) y los textos de su control (#464). Funciones
// puras: nada de aquí habla con el gateway.

export interface AreaAgrupada {
  id: string | null
  nombre: string
  entidades: HaEntity[]
}
export interface Planta {
  id: string | null
  nombre: string
  areas: AreaAgrupada[]
}

const SIN_PLANTA = 'Sin planta'
const SIN_AREA = 'Sin área'

// One shared collator: same order as localeCompare(b, 'es', { sensitivity: 'base' }) but without building
// the locale data on every comparison, which was half the JS of each HA state event in the Casa view.
export const porNombre = new Intl.Collator('es', { sensitivity: 'base' }).compare
const nombreDe = (e: HaEntity) => e.name || e.entity_id

/** Plantas por nivel y nombre, áreas y entidades por nombre; «Sin planta» y «Sin área» al final; sin ocultas ni vacíos. */
export function agrupar(snapshot: HaSnapshot): Planta[] {
  const areaDeDispositivo = new Map(snapshot.devices.map((d) => [d.id, d.area_id]))
  const porArea = new Map<string | null, HaEntity[]>()
  for (const e of snapshot.entities) {
    if (e.hidden) continue
    const area = e.area_id ?? (e.device_id ? (areaDeDispositivo.get(e.device_id) ?? null) : null)
    const lista = porArea.get(area) ?? []
    lista.push(e)
    porArea.set(area, lista)
  }

  const conEntidades = (area: HaArea | null): AreaAgrupada | null => {
    const lista = porArea.get(area?.area_id ?? null)
    if (!lista?.length) return null
    return { id: area?.area_id ?? null, nombre: area?.name ?? SIN_AREA, entidades: [...lista].sort((a, b) => porNombre(nombreDe(a), nombreDe(b))) }
  }
  const areasDe = (areas: HaArea[]): AreaAgrupada[] =>
    [...areas]
      .sort((a, b) => porNombre(a.name, b.name))
      .map(conEntidades)
      .filter((a): a is AreaAgrupada => a !== null)

  const conocidas = new Set(snapshot.areas.map((a) => a.area_id))
  const plantas: Planta[] = []
  const floors = [...snapshot.floors].sort((a, b) => (a.level ?? Infinity) - (b.level ?? Infinity) || porNombre(a.name, b.name))
  const idsPlanta = new Set(floors.map((f) => f.floor_id))
  for (const f of floors) {
    const areas = areasDe(snapshot.areas.filter((a) => a.floor_id === f.floor_id))
    if (areas.length) plantas.push({ id: f.floor_id, nombre: f.name, areas })
  }
  const sueltas = areasDe(snapshot.areas.filter((a) => !a.floor_id || !idsPlanta.has(a.floor_id)))
  // Entidades cuya área ya no existe cuentan como «Sin área».
  const huerfanas = [...porArea.entries()].filter(([id]) => id !== null && !conocidas.has(id)).flatMap(([, l]) => l)
  if (huerfanas.length) porArea.set(null, [...(porArea.get(null) ?? []), ...huerfanas])
  const sinArea = conEntidades(null)
  if (sinArea) sueltas.push(sinArea)
  if (sueltas.length) plantas.push({ id: null, nombre: SIN_PLANTA, areas: sueltas })
  return plantas
}

const normalizar = (s: string) => s.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase().trim()

/** Busca en nombre y entity_id (sin mayúsculas ni acentos) y por dominio; lo que queda vacío desaparece. */
export function filtrar(plantas: Planta[], texto: string, dominio: string): Planta[] {
  const q = normalizar(texto)
  if (!q && !dominio) return plantas
  const pasa = (e: HaEntity) =>
    (!dominio || e.domain === dominio) && (!q || normalizar(e.name ?? '').includes(q) || normalizar(e.entity_id).includes(q))
  return plantas
    .map((p) => ({ ...p, areas: p.areas.map((a) => ({ ...a, entidades: a.entidades.filter(pasa) })).filter((a) => a.entidades.length) }))
    .filter((p) => p.areas.length)
}

/** Lo de una entidad que cambia lo que dicen `/home/ha/controls` y `/home/ha/policies` (su estado no).
 * `area_id` y `device_id`: una regla de la casa por habitación o por aparato depende de dónde la pone HA. */
export function firmaControl(e: HaEntity): string {
  const a = e.attributes
  return JSON.stringify([e.entity_id, e.device_class, e.exposed, e.hidden, e.platform, e.registry_id, e.area_id, e.device_id, a.supported_features, a.code_format, a.code_arm_required])
}

export const firmaControles = (entities: HaEntity[]): string => entities.map(firmaControl).join('\n')

/** Aplica un evento `state` sin mutar. Una entidad que el snapshot no conoce lo deja igual (llegará en el siguiente). */
export function aplicarEstado(snapshot: HaSnapshot, evento: HaStateEvent): HaSnapshot {
  const i = snapshot.entities.findIndex((e) => e.entity_id === evento.entity_id)
  if (i < 0) return snapshot
  const entities = snapshot.entities.slice()
  if (evento.removed) entities.splice(i, 1)
  else {
    const e = snapshot.entities[i]!
    entities[i] = {
      ...e,
      state: evento.state ?? e.state,
      last_changed: evento.last_changed ?? e.last_changed,
      attributes: evento.attributes ?? e.attributes,
    }
  }
  return { ...snapshot, entities }
}

const ESTADOS: Record<string, string> = {
  on: 'Encendido',
  off: 'Apagado',
  unavailable: 'No disponible',
  unknown: 'Desconocido',
}

export function estadoLegible(entity: HaEntity): string {
  if (entity.state === null) return 'Sin estado'
  const fijo = ESTADOS[entity.state]
  if (fijo) return fijo
  const unidad = entity.attributes.unit_of_measurement
  return typeof unidad === 'string' && unidad ? `${entity.state} ${unidad}` : entity.state
}

/** El titular de la vista. «Sin túnel» = desconectado mientras el puente (/ws/ha) sí está conectado. */
export function textoCabecera(resumen: HaSummary | null, puenteConectado: boolean): string {
  if (!resumen) return 'Conectando…'
  switch (resumen.status) {
    case 'ready': {
      const n = resumen.counts.entities
      return `${statusLabel('ready')} · ${n} ${n === 1 ? 'entidad' : 'entidades'}`
    }
    case 'disconnected':
      return puenteConectado ? 'Home Assistant conectado, pero sin túnel' : statusLabel('disconnected')
    default:
      return statusLabel(resumen.status)
  }
}

const ESTADOS_COPIA: Record<HaStatus, string> = {
  ready: 'Home Assistant al día',
  syncing: 'Sincronizando con Home Assistant…',
  unavailable: 'Home Assistant no responde',
  auth_invalid: 'Home Assistant rechazó al usuario Fogar',
  // El interruptor de la integración está apagado: se enciende desde Home Assistant.
  disabled: 'Cortado desde Home Assistant',
  disconnected: 'Home Assistant sin conectar',
}

/** El estado de la copia de la casa, en una frase. Un estado que esta web no conoce cuenta como sin conectar. */
export function statusLabel(status: HaStatus): string {
  return (Object.hasOwn(ESTADOS_COPIA, status) && ESTADOS_COPIA[status]) || ESTADOS_COPIA.disconnected
}

// Control (#464).

const propio = <T>(tabla: Record<string, T>, clave: string | null | undefined): T | undefined =>
  typeof clave === 'string' && Object.hasOwn(tabla, clave) ? tabla[clave] : undefined

/** Las acciones de una entidad con su decisión (`GET /home/ha/controls`); ninguna si no es controlable. */
export function controlsFor(entityId: string, controls: HaControls): HaControl[] {
  return propio(controls, entityId) ?? []
}

const MOTIVOS: Record<string, string> = {
  delicate_requires_admin: 'Solo admins',
  not_exposed: 'No expuesta a Assist',
  entity_blocked: 'Bloqueada',
  house_rule: 'Una regla no te deja',
}

/** Los ajustes de una entidad, como se llaman en pantalla. */
export const MODOS: Record<HaPolicyMode, string> = {
  everyday: 'Cotidiana',
  all_delicate: 'Todo delicado',
  blocked: 'No se toca',
}

/** Por qué no se puede: el motivo corto de un `deny`. */
export function denyLabel(reason: string | null | undefined): string {
  return propio(MOTIVOS, reason) ?? 'Sin permiso'
}

const ERRORES: Record<string, string> = {
  missing_scope: 'No tienes permiso para controlar la casa.',
  ha_unavailable: 'Home Assistant no está disponible ahora.',
  entity_not_found: 'Esa entidad ya no está en Home Assistant.',
  unsupported_action: 'Esa entidad no admite esa acción.',
  invalid_params: 'Ese valor no vale para esta entidad.',
  not_classifiable: 'Esa entidad no se puede marcar como cotidiana.',
  no_registry_id: 'Home Assistant no identifica esa entidad: no se puede marcar como cotidiana.',
  action_not_allowed: 'No tienes permiso para esa acción.',
  confirmation_required: 'Esa acción necesita confirmación.',
  ha_timeout: 'Home Assistant no ha contestado a tiempo.',
  ha_action_failed: 'Home Assistant ha rechazado la orden.',
  network: 'No llego al gateway.',
}

/** El mensaje fijo de cada código de error de una orden; nunca texto del gateway ni de HA. */
export function actionError(code: string): string {
  return propio(ERRORES, code) ?? 'No se ha podido hacer. Prueba otra vez.'
}

/**
 * Una orden que Home Assistant rechazó (`ha_action_failed`). Con `ha_code: not_allowed` la integración Fogar
 * no la deja pasar: lo normal es que no esté expuesta a Assist, pero también da ese código a una acción que
 * aún no admite.
 */
export function haRejection(haCode: string | null): string {
  return haCode === 'not_allowed'
    ? 'Home Assistant no deja hacerlo desde Fogar. Comprueba que está expuesta a Assist (en Home Assistant: Ajustes → Asistentes de voz → Exponer); si lo está, su integración aún no admite esta acción.'
    : actionError('ha_action_failed')
}

const ACCIONES: Record<string, string> = {
  turn_on: 'Encender',
  turn_off: 'Apagar',
  toggle: 'Alternar',
  set_percentage: 'Cambiar la velocidad de',
  open_cover: 'Abrir',
  close_cover: 'Cerrar',
  stop_cover: 'Parar',
  set_cover_position: 'Mover',
  set_temperature: 'Cambiar la temperatura de',
  set_hvac_mode: 'Cambiar el modo de',
  media_play: 'Reproducir',
  media_pause: 'Pausar',
  media_stop: 'Parar',
  media_next_track: 'Siguiente',
  media_previous_track: 'Anterior',
  volume_set: 'Cambiar el volumen de',
  volume_mute: 'Silenciar',
  press: 'Pulsar',
  lock: 'Cerrar',
  unlock: 'Abrir',
  open: 'Desenclavar',
  alarm_arm_home: 'Armar en casa',
  alarm_arm_away: 'Armar fuera',
  alarm_arm_night: 'Armar de noche',
  alarm_disarm: 'Desarmar',
  close_valve: 'Cerrar',
  open_valve: 'Abrir',
  set_valve_position: 'Mover',
  start: 'Iniciar',
  pause: 'Pausar',
  stop: 'Parar',
  return_to_base: 'Volver a la base',
}
// `turn_on` no «enciende» una escena ni un script.
const ACCIONES_DE: Record<string, string> = { 'scene.turn_on': 'Activar', 'script.turn_on': 'Ejecutar' }

/** El verbo de una acción del catálogo («Abrir», «Encender»…); una que esta web no conoce, tal cual. */
export function accionLegible(domain: string, action: string): string {
  return propio(ACCIONES_DE, `${domain}.${action}`) ?? propio(ACCIONES, action) ?? action
}

const TIPOS: Record<string, string> = {
  light: 'Luces',
  switch: 'Enchufes e interruptores',
  input_boolean: 'Interruptores virtuales',
  fan: 'Ventiladores',
  cover: 'Persianas y puertas de garaje',
  climate: 'Termostatos y aire',
  media_player: 'Altavoces y reproductores',
  scene: 'Escenas',
  script: 'Scripts',
  button: 'Botones',
  input_button: 'Botones virtuales',
  lock: 'Cerraduras',
  alarm_control_panel: 'Alarma',
  valve: 'Válvulas',
  siren: 'Sirenas',
  vacuum: 'Aspiradoras',
}

/** Un tipo de aparato («Luces»); uno que esta web no conoce, tal cual. */
export const tipoLegible = (domain: string): string => propio(TIPOS, domain) ?? domain

const RESULTADOS: Record<string, string> = {
  ok: 'Hecho',
  denied: 'Denegada',
  confirmation_required: 'Sin confirmar',
  ha_timeout: 'HA no contestó',
  ha_action_failed: 'HA la rechazó',
  ha_unavailable: 'HA no disponible',
  invalid: 'No válida',
}

/** Cómo acabó una orden del registro. */
export function resultadoLegible(outcome: string): string {
  return propio(RESULTADOS, outcome) ?? outcome
}
