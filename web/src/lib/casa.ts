import type { HaArea, HaEntity, HaSnapshot, HaStateEvent, HaSummary } from '@/api/types'

// La casa de Home Assistant, lista para pintar (#462). Solo lectura: nada de aquí escribe a HA.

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

const porNombre = (a: string, b: string) => a.localeCompare(b, 'es', { sensitivity: 'base' })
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
      return `Home Assistant al día · ${n} ${n === 1 ? 'entidad' : 'entidades'}`
    }
    case 'syncing':
      return 'Sincronizando con Home Assistant…'
    case 'unavailable':
      return 'Home Assistant no responde'
    case 'auth_invalid':
      return 'Home Assistant rechazó al usuario Fogar'
    default:
      return puenteConectado ? 'Home Assistant conectado, pero sin túnel' : 'Home Assistant sin conectar'
  }
}
