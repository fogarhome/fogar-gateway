import type { AgentRow } from '@/api/types'
import { parseIso } from './format'
import { MOTIVOS } from './roles'

// Personas de baja y agentes eliminados: se pueden recuperar hasta `purge_at`; ese día se borran.
const DIAS = 30
const fecha = new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'long' })
const medianoche = (d: Date) => new Date(d).setHours(0, 0, 0, 0)

/** «29 de enero» */
export const diaDe = (iso: string) => fecha.format(parseIso(iso))
/** Hasta cuándo se podrá recuperar lo que se quite ahora. */
export function finDePlazo(hoy = new Date()): string {
  const d = new Date(hoy)
  d.setDate(d.getDate() + DIAS)
  return fecha.format(d)
}
export const vencido = (purgeAt: string, ahora = new Date()) => parseIso(purgeAt) <= ahora

/** «Se borra el 29 de enero»; la última semana, los días que faltan. */
export function seBorra(purgeAt: string, ahora = new Date()): string {
  if (vencido(purgeAt, ahora)) return 'Borrándose…'
  // Días del calendario, no de 24 horas; el redondeo salva el cambio de hora.
  const dias = Math.round((medianoche(parseIso(purgeAt)) - medianoche(ahora)) / 86_400_000)
  if (dias > 7) return `Se borra el ${diaDe(purgeAt)}`
  return dias === 0 ? 'Se borra hoy' : dias === 1 ? 'Se borra mañana' : `Se borra en ${dias} días`
}

/** Por qué no se puede eliminar un agente y qué hacer antes. */
export function porQueSeQueda(stays: NonNullable<AgentRow['stays']>, kind: AgentRow['kind']): string {
  const { reason, name } = stays
  // A quien tiene uno propio no se le cambian los agentes en su ficha: se le añade desde la de uno común.
  if (name && reason === 'agent_only_of_person' && kind === 'own') return `Es el único que tiene ${name}. Añade antes a ${name} a uno común, aquí en Agentes.`
  if (name && reason === 'agent_only_of_person') return `Es el único que tiene ${name}. Dale otro antes en Personas.`
  if (name && reason === 'agent_only_of_device') return `Es el único que puede usar «${name}». Dale otro antes en Clientes.`
  return MOTIVOS[reason]!
}
