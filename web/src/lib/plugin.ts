import { errorCode } from '@/api/haControl'
import type { PluginJob } from '@/api/types'

// El plugin Fogar de OpenClaw (5.5): comparar versiones y los textos fijos de lo que manda el gateway,
// con la misma redacción que `fogar-gw plugin` (cli/plugin.py). Nunca el `detail` del servidor.

/** `X.Y.Z` como lista de números, como `version_key` de cli/tools.py; `null` si no es una versión. */
function versionKey(version: unknown): number[] | null {
  return typeof version === 'string' && /^\d+(\.\d+)*$/.test(version) ? version.split('.').map(Number) : null
}

/** ¿Es `latest` posterior a `installed`? Como `newer` de cli/tools.py: false si alguna no es una versión. */
export function newer(latest: unknown, installed: unknown): boolean {
  const a = versionKey(latest)
  const b = versionKey(installed)
  if (!a || !b) return false
  // Como las tuplas de Python: la primera cifra distinta manda y, si una es prefijo de la otra, la más larga.
  for (let i = 0; i < Math.min(a.length, b.length); i++) if (a[i] !== b[i]) return a[i]! > b[i]!
  return a.length > b.length
}

const NO_SE_PUEDE: Record<string, string> = {
  remote_orchestrator: 'OpenClaw está en otra máquina, así que el gateway no puede instalarlo. Hazlo allí con estos comandos:',
  openclaw_not_found:
    'No encuentro el comando de OpenClaw en esta máquina. Dile al gateway dónde está con «fogar-gw config set OPENCLAW_BIN /ruta/a/openclaw» o instálalo a mano con estos comandos:',
}

/** Por qué no se puede instalar desde el panel y qué hacer. */
export function cannotInstallText(reason: string | undefined): string {
  return (reason && Object.hasOwn(NO_SE_PUEDE, reason) ? NO_SE_PUEDE[reason] : null) ?? 'Desde aquí no se puede instalar. Hazlo a mano en la máquina de OpenClaw:'
}

/** Lo mismo que hace el gateway, a mano en la máquina de OpenClaw (`manual_steps` de cli/plugin.py). */
export function manualSteps(version: string): string[] {
  const paquete = `fogarhome-openclaw-plugin-fogar-${version}.tgz`
  return [
    `gh release download v${version} -R fogarhome/fogar-openclaw -p ${paquete} -p SHA256SUMS`,
    'sha256sum -c --ignore-missing SHA256SUMS',
    `openclaw plugins install npm-pack:./${paquete} --force`,
  ]
}

const FALLO: Record<string, string> = {
  download_failed: 'No se pudo descargar de GitHub. Prueba otra vez en un rato.',
  too_large: 'El paquete pesa más de lo permitido. No se ha instalado nada.',
  checksum_mismatch: 'El paquete no coincide con su suma de comprobación. No se ha instalado nada.',
  consent_required: 'Trae permisos nuevos y hay que aceptarlos. No se ha instalado nada.',
  install_failed: 'OpenClaw no pudo instalarlo. Míralo con «openclaw plugins inspect fogar».',
  install_timeout: 'OpenClaw tardó más de 5 minutos en instalarlo.',
  not_applied:
    'OpenClaw lo ha guardado, pero sigue con la versión anterior. Se aplicará al reiniciar OpenClaw (o con «openclaw plugins reload fogar» sin turnos en marcha).',
  internal_error: 'Error interno del gateway. Míralo con «fogar-gw logs».',
}

/** La instalación en una frase: en curso, hecha o fallida con su motivo en claro. */
export function jobText(job: PluginJob): string {
  if (job.status === 'installing') return `Instalando el plugin ${job.version}… OpenClaw tarda hasta un minuto en recargarlo.`
  if (job.status === 'done') return `Plugin ${job.version} instalado.`
  const motivo = job.reason && Object.hasOwn(FALLO, job.reason) ? FALLO[job.reason] : 'No se sabe por qué. Míralo con «fogar-gw logs».'
  return `La instalación de ${job.version} falló. ${motivo}`
}

const ERROR: Record<string, string> = {
  confirmation_required: 'Falta confirmar la instalación. Vuelve a pulsar «Instalar».',
  install_in_progress: 'Ya hay una instalación en marcha. Espera a que acabe.',
  unknown_version: 'Esa versión ya no está entre las publicadas. Pulsa «Comprobar ahora» y elige otra.',
  cannot_install: 'Desde aquí no se puede instalar. Pulsa «Comprobar ahora» para ver por qué y qué hacer.',
  audit_unavailable: 'No se pudo apuntar en el registro, así que no se ha instalado nada. Prueba otra vez en unos segundos.',
  missing_scope: 'Este aparato no tiene permiso para gestionar el plugin.',
  unauthorized: 'Tu sesión ya no vale. Vuelve a entrar.',
  network: 'No llego al gateway. Comprueba la conexión y prueba otra vez.',
}

/** El texto fijo de un fallo de la API del plugin, por su código estable (nunca el `detail` del servidor). */
export function pluginError(e: unknown): string {
  const code = errorCode(e)
  return Object.hasOwn(ERROR, code) ? ERROR[code]! : 'No he podido hacerlo. Prueba otra vez en unos segundos.'
}
