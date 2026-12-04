import { api } from './http'
import type { DeviceProfile, ToolCallRow, ToolFamily } from './types'

// Herramientas de los aparatos para el agente (#480): `/home/devices/{id}/profiles` (home_routes.py)
// y `/home/tools/calls` (tools_routes.py). Los errores llegan como `{detail: {code}}`; el código lo
// saca `errorCode` de haControl.ts.

const enc = encodeURIComponent

/** Filas del registro por página. */
export const CALLS_PAGE = 30

/** Los perfiles personales del aparato y su persona enlazada. */
export const getProfiles = (clientId: string) => api<DeviceProfile[]>(`/home/devices/${enc(clientId)}/profiles`)
/** Enlaza el perfil con una persona (`null`: sin enlazar). 404 `profile_not_found`, 409 `profile_conflict`, 422 `invalid_user`. */
export const linkProfile = (clientId: string, profileId: string, userId: string | null) =>
  api<void>(`/home/devices/${enc(clientId)}/profiles/${enc(profileId)}`, { method: 'PUT', body: JSON.stringify({ user_id: userId }) })
export const deleteProfile = (clientId: string, profileId: string) =>
  api<void>(`/home/devices/${enc(clientId)}/profiles/${enc(profileId)}`, { method: 'DELETE' })

/** Activa o desactiva una herramienta del aparato (solo admin). 422 `invalid_tool`. */
export const setToolEnabled = (clientId: string, tool: string, enabled: boolean) =>
  api<void>(`/home/devices/${enc(clientId)}/tools/${enc(tool)}`, { method: 'PUT', body: JSON.stringify({ enabled }) })

/** Las familias del hogar y su aparato (solo admin). */
export const getFamilies = () => api<ToolFamily[]>('/home/tools/families')
/** Da la familia a un aparato del hogar (`null`: vacante hasta que un admin la asigne). 422 `family_not_allowed`
 * (aparato personal) o `device_cannot_provide` (desactivado o sin `tools:provide`). */
export const assignFamily = (family: string, deviceId: string | null) =>
  api<ToolFamily>(`/home/tools/families/${enc(family)}`, { method: 'PUT', body: JSON.stringify({ device_id: deviceId }) })

/** El registro (`home:admin`), lo más reciente primero; `before` = las de `id` menor. */
export const getToolCalls = (before?: number) =>
  api<ToolCallRow[]>(`/home/tools/calls?limit=${CALLS_PAGE}${before ? `&before=${before}` : ''}`)
