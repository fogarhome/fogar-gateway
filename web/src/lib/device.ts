// El nombre con el que este navegador aparece en «Mis dispositivos»: navegador y sistema, sin más
// detalle (no hace falta saber la versión para reconocerlo).
export function deviceName(ua: string): string {
  const navegador = /Edg\//.test(ua)
    ? 'Edge'
    : /Firefox\//.test(ua)
      ? 'Firefox'
      : /Chrome\//.test(ua)
        ? 'Chrome'
        : /Safari\//.test(ua)
          ? 'Safari'
          : 'Navegador'
  const sistema = /iPhone/.test(ua)
    ? 'iPhone'
    : /iPad/.test(ua)
      ? 'iPad'
      : /Android/.test(ua)
        ? 'Android'
        : /Mac OS X|Macintosh/.test(ua)
          ? 'Mac'
          : /Windows/.test(ua)
            ? 'Windows'
            : /Linux/.test(ua)
              ? 'Linux'
              : null
  return sistema ? `${navegador} en ${sistema}` : navegador
}

const INSTALACION = 'fogar.installation'

/**
 * El identificador de este navegador: con él, volver a entrar es el mismo dispositivo y no otro más.
 * Aleatorio, no es una credencial, y sobrevive a cerrar sesión. `undefined` si no se puede guardar:
 * se entra sin él. Con `getRandomValues` porque `randomUUID` no existe por HTTP.
 */
export function installationId(): string | undefined {
  try {
    const guardado = localStorage.getItem(INSTALACION)
    if (guardado && /^[\w-]{32,128}$/.test(guardado)) return guardado
    const nuevo = Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) => b.toString(16).padStart(2, '0')).join('')
    localStorage.setItem(INSTALACION, nuevo)
    return nuevo
  } catch {
    return undefined
  }
}
