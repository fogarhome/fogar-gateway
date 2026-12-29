import { ApiError } from '@/api/http'
import type { Conversation } from '@/api/types'
import { formatShortDate } from './format'

/** El título de OpenClaw o, si no lo tiene (o no responde), uno honesto con el día. */
export function conversationTitle(c: Pick<Conversation, 'title' | 'kind' | 'day' | 'created_at'>, now = new Date()): string {
  const title = c.title?.trim()
  if (title) return title
  if (c.kind === 'default' && c.day) return `Conversación del ${formatShortDate(c.day, now)}`
  return `Sin título · ${formatShortDate(c.created_at, now)}`
}

/** Qué clase de conversación es, solo cuando aporta: la del día (diaria). */
export function conversationKind(kind: string): string | null {
  if (kind === 'default') return 'diaria'
  return null
}

/** De quién es (4.0): privada de su persona o del hogar, la ven todos los de casa. */
export const conversationScope = (c: Pick<Conversation, 'owner_user_id'>) =>
  c.owner_user_id ? 'privada' : 'del hogar'

/**
 * Quién dijo una línea de lo leído de OpenClaw, que no trae quién la envió: en una privada tuya,
 * lo del usuario es tuyo («Tú», como en vivo); en una del hogar puede ser de cualquier aparato.
 */
export function historyAuthor(
  role: 'user' | 'assistant',
  c: Pick<Conversation, 'owner_user_id'> | null,
  userId: string | null | undefined,
): string {
  if (role !== 'user') return 'Fogar'
  return userId && c?.owner_user_id === userId ? 'Tú' : 'Persona'
}

const NOT_DELETED: Record<string, string> = {
  orchestrator_unavailable: 'OpenClaw no responde ahora. No se ha borrado nada: prueba más tarde.',
  orchestrator_admin_required: 'A Fogar le falta permiso en OpenClaw para eliminar chats. No se ha borrado nada; lo arregla quien administra la casa.',
  orchestrator_error: 'OpenClaw no ha aceptado eliminarlo. No se ha borrado nada.',
  audit_unavailable: 'Fogar no ha podido apuntarlo en su registro. No se ha borrado nada: prueba otra vez.',
}

/**
 * Cómo acabó un borrado que no se confirmó: seguro que no, sigue en marcha o no se sabe (docs/client-protocol.md §14).
 * `unfinished`: ya había un intento sin confirmar, así que «no se ha borrado nada» solo valdría para este.
 */
export function deleteErrorText(e: unknown, name: string, unfinished = false): { title: string; body: string } {
  const { message, status } = e instanceof ApiError ? e : { message: '', status: 0 }
  if (message === 'conversation_delete_unconfirmed' || (unfinished && message in NOT_DELETED))
    return {
      title: `Eliminando «${name}»`,
      body: 'Está tardando más de lo normal. Lo más probable es que Fogar siga con ello y el chat desaparezca solo. Si dentro de un rato sigue ahí, elimínalo otra vez.',
    }
  const known = status === 401 || status === 403 ? 'No tienes permiso para eliminarlo aquí.' : NOT_DELETED[message]
  if (known) return { title: `No se ha eliminado «${name}»`, body: known }
  return {
    title: `No se sabe si se ha eliminado «${name}»`,
    body: `${status ? 'Algo ha fallado en el gateway' : 'Se ha cortado la conexión'}. Si el chat sigue en la lista, elimínalo otra vez.`,
  }
}
