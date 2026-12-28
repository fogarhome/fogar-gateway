import type { AgentRow, OwnAgent } from '@/api/types'
import type { EstadoTono } from '@/components/FgEstado.vue'

// Por qué está parado el agente propio de alguien (`services/agent_setup.py`) y qué hacer.
const PARADO: Record<string, string> = {
  name_taken: 'OpenClaw ya tenía un agente con ese nombre y Fogar no lo toca. Borra a esta persona y añádela con otro nombre de agente.',
  agent_changed: 'No está cerrado del todo: alguien lo ha cambiado en OpenClaw, o esta versión de Fogar pide un límite más. No contesta a nadie hasta que lo vuelvas a cerrar.',
  workspace_changed: 'En OpenClaw tiene otra carpeta, así que ya no es seguro que sea el suyo. Devuélvesela allí, o borra ese agente, y reintenta.',
  agent_missing: 'Alguien lo ha quitado de OpenClaw. Reintenta para crearlo otra vez.',
  not_closed: 'OpenClaw le ofrece más herramientas de las permitidas, así que no se activa.',
  no_admin: 'OpenClaw no deja a Fogar crear agentes. Dale ese permiso y seguirá solo.',
  no_model: 'OpenClaw no tiene un modelo por defecto. Ponle uno y reintenta.',
  config_rejected: 'OpenClaw ha rechazado el agente. Mira sus registros y reintenta.',
  unsupported: 'Este OpenClaw no permite añadir agentes así. Añade antes uno en OpenClaw o actualízalo.',
}

type Estado = Pick<OwnAgent | AgentRow, 'state' | 'reason'>
const COGIDO = 'OpenClaw ya tenía un agente con ese nombre y Fogar no lo toca. Crea otro con otro nombre.'

export function estadoPropio(a: Estado, comun = false): { tono: EstadoTono; texto: string } {
  if (a.state === 'ready') return { tono: 'ok', texto: 'Listo' }
  if (!a.reason) return { tono: 'warn', texto: 'Preparando… Hasta que esté listo no puede hablar. Si OpenClaw está apagado, seguirá solo cuando vuelva.' }
  if (comun && a.reason === 'name_taken') return { tono: 'bad', texto: COGIDO }
  return { tono: 'bad', texto: PARADO[a.reason] ?? 'No se ha podido preparar. Reintenta.' }
}
/** Se está haciendo solo: hay que volver a mirar. */
export const enMarcha = (a: Estado | null | undefined) => a?.state === 'pending' && (!a.reason || a.reason === 'no_admin')
