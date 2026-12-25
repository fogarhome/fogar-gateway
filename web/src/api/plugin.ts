import { api } from './http'
import type { PluginJob, PluginOverview } from './types'

// El plugin Fogar de OpenClaw (5.5): /system/orchestrator/plugin de src/fogar_gateway/api/system_routes.py.
// Los errores llegan como `{detail: {code}}`; el código lo saca `errorCode` de haControl.ts.

const PATH = '/system/orchestrator/plugin'
// El gateway puede estar preguntando a GitHub (10 s como mucho), como el `API_TIMEOUT_S` de la CLI.
const TIMEOUT_MS = 15_000

/** La instalada, las publicadas y si se puede instalar desde aquí (la lista sale de la caché). */
export const getPlugin = () => api<PluginOverview>(PATH, { timeoutMs: TIMEOUT_MS })
/** Lo mismo preguntando ya a GitHub (como mucho una vez por minuto; antes, la caché). */
export const checkPlugin = () => api<PluginOverview>(`${PATH}/check`, { method: 'POST', timeoutMs: TIMEOUT_MS })
/** Empieza a instalar `version` (202); el progreso llega por `/system/state` (`tools.job`). Solo tras confirmarlo.
 *  `aceptar`: acepta los permisos que enseñó un `consent_required` de esa versión. */
export const installPlugin = async (version: string, aceptar = false) =>
  (await api<{ job: PluginJob }>(`${PATH}/install`, { method: 'POST', body: JSON.stringify({ version, confirm: true, ...(aceptar && { accept_capabilities: true }) }) })).job
