import type { EstadoTono } from '@/components/FgEstado.vue'
import type { ToolsState } from '@/api/types'

// Herramientas de los aparatos para el agente (#480): los textos fijos de lo que manda el gateway.
// Nunca texto de excepción ni argumentos: solo códigos estables y nombres de herramienta.

/** El estado del plugin Fogar para «Sistema», con la misma redacción que `fogar-gw status` (cli/tools.py). */
export function pluginStatus(b: ToolsState): { tono: EstadoTono; texto: string } {
  if (b.status === 'missing') return { tono: 'off', texto: 'Plugin Fogar no instalado' }
  if (b.status === 'unknown') return { tono: 'off', texto: 'Sin comprobar el plugin Fogar: OpenClaw no está conectado' }
  if (b.status !== 'ok') return { tono: 'bad', texto: 'El plugin Fogar no responde bien' }
  const familias = Object.keys(b.families)
  const n = b.devices
  const texto = `Plugin Fogar v${b.version ?? '?'} · ${familias.length ? `familias: ${familias.join(', ')}` : 'sin familias'} · ${n} ${n === 1 ? 'aparato' : 'aparatos'}`
  if (!b.unknown_tools.length) return { tono: 'ok', texto }
  return { tono: 'warn', texto: `${texto} · hay aparatos con herramientas que el plugin no conoce (${b.unknown_tools.join(', ')}): actualiza el plugin` }
}

const PERFIL: Record<string, string> = {
  profile_conflict: 'Esa persona ya tiene otro perfil de este tipo en el aparato. Desenlázalo antes.',
  profile_not_found: 'Ese perfil ya no está en el aparato.',
  invalid_user: 'Esa persona no puede tener perfil en este aparato.',
}

/** El mensaje fijo de un fallo al enlazar o quitar un perfil, por su código estable. */
export function profileError(code: string): string {
  return Object.hasOwn(PERFIL, code) ? PERFIL[code]! : 'No he podido guardarlo. Prueba otra vez.'
}

const RESULTADO: Record<string, string> = {
  ok: 'Hecha',
  not_allowed: 'No permitida',
  device_offline: 'Aparato sin conexión',
  timeout: 'Sin respuesta a tiempo',
  invalid_args: 'Argumentos no válidos',
  device_error: 'Error del aparato',
  device_busy: 'Aparato ocupado',
  fogar_unavailable: 'Fogar no disponible',
  orchestrator_disconnected: 'OpenClaw se cayó',
}

/** Cómo acabó una llamada del registro; un código que esta web no conoce se enseña tal cual. */
export function callOutcome(outcome: string): string {
  return Object.hasOwn(RESULTADO, outcome) ? RESULTADO[outcome]! : outcome
}
