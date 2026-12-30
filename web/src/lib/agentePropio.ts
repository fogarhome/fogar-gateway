import type { AgentRow, OwnAgent } from '@/api/types'
import type { EstadoTono } from '@/components/FgEstado.vue'
import { vencido } from './baja'

// Por qué está parado el agente propio de alguien (`services/agent_setup.py`) y qué hacer.
const PARADO: Record<string, string> = {
  name_taken: 'OpenClaw ya tenía otro agente con ese nombre y Fogar no lo toca. Libera ese nombre en OpenClaw y reintenta.',
  agent_changed: 'Puede más de lo que debería: alguien lo ha cambiado en OpenClaw, o esta versión de Fogar pide un límite más. No contesta a nadie hasta que lo vuelvas a limitar.',
  workspace_changed: 'En OpenClaw tiene otra carpeta, así que ya no es seguro que sea el suyo. Devuélvesela allí, o borra ese agente, y reintenta.',
  agent_missing: 'Alguien lo ha quitado de OpenClaw. Reintenta para crearlo otra vez.',
  not_closed: 'OpenClaw le ofrece más herramientas de las permitidas, así que no se activa.',
  no_admin: 'OpenClaw no deja a Fogar crear agentes. Dale ese permiso y seguirá solo.',
  no_model: 'OpenClaw no tiene un modelo por defecto. Ponle uno y reintenta.',
  config_rejected: 'OpenClaw ha rechazado el agente. Mira sus registros y reintenta.',
  unsupported: 'Este OpenClaw no permite añadir agentes así. Añade antes uno en OpenClaw o actualízalo.',
}

type Estado = Pick<OwnAgent | AgentRow, 'state' | 'reason'>

export function estadoPropio(a: Estado): { tono: EstadoTono; texto: string } {
  if (a.state === 'ready') return { tono: 'ok', texto: 'Listo' }
  if (!a.reason) return { tono: 'warn', texto: 'Preparando… Hasta que esté listo no puede hablar. Si OpenClaw está apagado, seguirá solo cuando vuelva.' }
  return { tono: 'bad', texto: PARADO[a.reason] ?? 'No se ha podido preparar. Reintenta.' }
}
/** Lo que falta para quitar de OpenClaw uno eliminado; nada si ya no está o nunca llegó a estar. `suyo`, si se cuenta en la ficha de su persona. */
export function estadoBaja(a: Estado, suyo: boolean): { tono: EstadoTono; texto: string } | null {
  if (a.reason === 'workspace_changed')
    return { tono: 'bad', texto: `En OpenClaw hay otro agente con el nombre ${suyo ? 'del suyo' : 'de este'}, y Fogar no lo toca. Quítalo allí y reintenta.` }
  const falta = suyo ? 'Falta quitar su agente de OpenClaw' : 'Falta quitarlo de OpenClaw'
  if (a.reason === 'no_admin') return { tono: 'bad', texto: `${falta}, que no deja a Fogar hacerlo. Dale ese permiso y seguirá solo.` }
  if (a.reason !== 'removing') return null
  return { tono: 'warn', texto: `${falta}. Si ahora no responde, Fogar lo hará en cuanto vuelva.` }
}
/** Se está haciendo solo: hay que volver a mirar. Con `purgeAt`, es quitarlo, y pasado el plazo ya no hay nada que ver. */
export const enMarcha = (a: Estado | null | undefined, purgeAt?: string | null) =>
  a?.state === 'pending' && (purgeAt ? ['removing', 'no_admin'].includes(a.reason ?? '') && !vencido(purgeAt) : !a.reason || a.reason === 'no_admin')
