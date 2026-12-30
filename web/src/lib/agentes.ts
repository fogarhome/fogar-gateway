import type { AgentRow, ToolGroup, UserRow } from '@/api/types'
import { seBorra } from './baja'
import { dondeEjecuta } from './ejecucion'
import { enumerar } from './roles'

export const USOS: { id: ToolGroup; texto: string; pista?: string }[] = [
  { id: 'web', texto: 'Internet', pista: 'Buscar y leer páginas' },
  { id: 'home', texto: 'La casa', pista: 'Lo que pueda tocar quien le hable' },
  { id: 'tv', texto: 'La tele' },
  { id: 'reminders', texto: 'Recordatorios y temporizadores' },
]

export const nombreDe = (a: AgentRow) => a.name || a.id

/** Del id al nombre; si dos se llaman igual, con el id. Uno eliminado sigue en las listas, por si vuelve, y se dice. Sin la lista, el id. */
export function nombrador(agentes: AgentRow[]): (id: string) => string {
  const nombres = agentes.map((a) => nombreDe(a) + (a.purge_at && !a.with_person ? ' (eliminado)' : ''))
  const de = new Map(agentes.map((a, i) => [a.id, nombres.filter((n) => n === nombres[i]).length > 1 ? `${nombres[i]} (${a.id})` : nombres[i]!]))
  return (id) => de.get(id) ?? id
}

/** Quién tiene acceso, esté o no listo el agente (`people` se vacía mientras se prepara). */
export const usan = (a: AgentRow, gente: UserRow[]) =>
  a.kind === 'common' ? gente.filter((u) => u.allowed_agents === null || u.allowed_agents.includes(a.id)) : gente.filter((u) => a.people.includes(u.id))

/** Lo que se lee bajo su nombre en la lista. */
export function resumen(a: AgentRow, gente: UserRow[]): string {
  if (a.purge_at) return seBorra(a.purge_at)
  if (a.kind === 'unmanaged') {
    const donde = a.terminal === 'server' ? 'Abre la terminal del servidor' : dondeEjecuta({ agent: a.id, terminal: a.terminal, files: a.files })
    return a.default ? `Por defecto · ${donde.toLowerCase()}` : donde
  }
  if (a.kind === 'own' && !a.user_id) return 'Su persona ya no está'
  if (a.state !== 'ready') return a.reason ? 'Necesita atención' : 'Preparando…'
  if (a.kind === 'own') return `Solo ${gente.find((u) => u.id === a.user_id)?.display_name ?? 'su persona'}`
  return `Lo usan ${enumerar([...usan(a, gente).filter((u) => u.is_active).map((u) => u.display_name), 'la casa'])}`
}

/** El id en OpenClaw a partir del nombre: minúsculas sin acentos, cifras y guiones. Vacío si no queda nada. */
export const idDesde = (nombre: string) =>
  nombre
    .normalize('NFD')
    .replace(/\p{Diacritic}/gu, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
export const ID_VALIDO = /^[A-Za-z0-9][\w-]{0,63}$/
