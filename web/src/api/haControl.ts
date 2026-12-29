import { api, ApiError } from './http'
import type { HaActionRow, HaControls, HaOrder, HaPolicies, HaPolicyMode, HaReach, HaRule, HaRuleInput, HaSnapshot } from './types'

// Control de la casa (#464): /home/ha de src/fogar_gateway/api/ha_control_routes.py. Los errores
// llegan como `{detail: {code, …}}` con un código estable; nunca texto de Home Assistant.

const json = (body: unknown) => JSON.stringify(body)
const enc = encodeURIComponent

/** Filas del registro por página. */
export const ACTIONS_PAGE = 30

/** Una orden sobre una entidad (`home:control`). El gateway espera a HA hasta 10 s (504 `ha_timeout`). */
export const postAction = (entityId: string, order: HaOrder & { confirm?: boolean }) =>
  api<{ ok: true }>(`/home/ha/entities/${enc(entityId)}/actions`, {
    method: 'POST',
    body: json({
      action: order.action,
      ...(order.params ? { params: order.params } : {}),
      ...(order.confirm ? { confirm: true } : {}),
    }),
    timeoutMs: 20_000,
  })

/** Lo que quien llama puede hacer con cada entidad; 503 `ha_unavailable` si la copia no está lista. */
export const getControls = async () => (await api<{ entities: HaControls }>('/home/ha/controls')).entities

/** Los ajustes por entidad y lo que queda sin clasificar (`home:admin`). */
export const getPolicies = () => api<HaPolicies>('/home/ha/policies')
export const putPolicy = (entityId: string, mode: HaPolicyMode) =>
  api<{ ok: true }>(`/home/ha/policies/${enc(entityId)}`, { method: 'PUT', body: json({ mode }) })
export const deletePolicy = (entityId: string) =>
  api<{ ok: true }>(`/home/ha/policies/${enc(entityId)}`, { method: 'DELETE' })

/** El registro (`home:admin`), lo más reciente primero; `before` = las de `id` menor. */
export const getActions = async (before?: number) =>
  (await api<{ actions: HaActionRow[] }>(`/home/ha/actions?limit=${ACTIONS_PAGE}${before ? `&before=${before}` : ''}`)).actions

/** La casa de ahora, una vez (sin seguirla); 503 `ha_unavailable` si la copia no está lista. */
export const getHouse = () => api<Omit<HaSnapshot, 'type'>>('/home/ha/home')
/** Las reglas de la casa (permiso «Roles»). */
export const getRules = async () => (await api<{ rules: HaRule[] }>('/home/ha/rules')).rules
export const createRule = (body: HaRuleInput) => api<HaRule>('/home/ha/rules', { method: 'POST', body: json(body) })
export const deleteRule = (id: string) => api<void>(`/home/ha/rules/${enc(id)}`, { method: 'DELETE' })
export const getReach = (who: { user_id: string } | { role: string }) =>
  api<HaReach>(`/home/ha/rules/reach?${new URLSearchParams(who)}`)

/**
 * El código estable de un fallo: el de `{detail: {code}}`, `missing_scope` (que sigue llegando
 * como texto), `unauthorized` (401), `network` (sin respuesta) o `error` (cualquier otro).
 */
export function errorCode(e: unknown): string {
  if (!(e instanceof ApiError)) return 'error'
  if (e.kind === 'network') return 'network'
  if (e.status === 401) return 'unauthorized'
  if (typeof e.detail?.code === 'string') return e.detail.code
  return e.message === 'missing_scope' ? 'missing_scope' : 'error'
}

/** El `reason` de un 403 `action_not_allowed`, si viene. */
export function errorReason(e: unknown): string | null {
  const reason = e instanceof ApiError ? e.detail?.reason : null
  return typeof reason === 'string' ? reason : null
}

/** El `ha_code` de un 502 `ha_action_failed` (el código de Home Assistant, si tiene forma segura). */
export function errorHaCode(e: unknown): string | null {
  const code = e instanceof ApiError ? e.detail?.ha_code : null
  return typeof code === 'string' ? code : null
}
