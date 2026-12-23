import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

// La sesión de esta web (4.0): el token de este navegador como dispositivo personal (de
// /auth/login) y quién es su persona. El token va como Bearer a /admin y /auth y como
// token al WebSocket; nunca se enseña.
export type Role = 'owner' | 'admin' | 'member'

export interface SessionUser {
  id: string
  username: string
  display_name: string
  role: Role
}

interface Stored {
  token: string
  /** Este navegador como dispositivo (su `client_id`): sus conversaciones se escriben aquí. */
  deviceId: string
  user: SessionUser
  /** Los scopes efectivos de este aparato (de /auth/login y /auth/me); falta en una sesión de antes. */
  scopes?: string[]
  /** Los niveles de acceso que puede usar (`read`, `operate`, `sensitive`, `manage`; de /auth/login y
   * /auth/me); falta en una sesión de antes: hasta que conteste /auth/me no se enseña lo de admin. */
  levels?: string[]
}

const KEY = 'fogar.session'
const OLD_KEY = 'fogar.adminToken' // la 3.x guardaba aquí el ADMIN_TOKEN: ya no sirve

// El almacenamiento del navegador puede fallar (ventana privada, datos bloqueados):
// cada acceso va protegido y la web sigue funcionando sin recordar nada.
function read(): Stored | null {
  try {
    localStorage.removeItem(OLD_KEY)
    sessionStorage.removeItem(OLD_KEY)
    const raw = localStorage.getItem(KEY) ?? sessionStorage.getItem(KEY)
    const parsed = raw ? (JSON.parse(raw) as Partial<Stored>) : null
    return parsed?.token && parsed.user && parsed.deviceId ? (parsed as Stored) : null
  } catch {
    return null
  }
}

function write(value: Stored, remember: boolean): void {
  try {
    ;(remember ? localStorage : sessionStorage).setItem(KEY, JSON.stringify(value))
    ;(remember ? sessionStorage : localStorage).removeItem(KEY)
  } catch {
    // sin almacenamiento: la sesión vive solo en memoria
  }
}

// Con `token`, solo la sesión de esta pestaña; sin él, todo lo guardado.
function forget(token?: string | null): void {
  try {
    for (const s of [localStorage, sessionStorage])
      if (token === undefined || (JSON.parse(s.getItem(KEY) ?? 'null') as Partial<Stored> | null)?.token === token) s.removeItem(KEY)
  } catch {
    // nada que borrar
  }
}

export const useSessionStore = defineStore('session', () => {
  const stored = read()
  const token = ref<string | null>(stored?.token ?? null)
  const user = ref<SessionUser | null>(stored?.user ?? null)
  const deviceId = ref<string | null>(stored?.deviceId ?? null)
  const scopes = ref<string[]>(Array.isArray(stored?.scopes) ? stored.scopes.filter((s) => typeof s === 'string') : [])
  const levels = ref<string[]>(Array.isArray(stored?.levels) ? stored.levels.filter((s) => typeof s === 'string') : [])
  let remembered = (() => {
    try {
      return localStorage.getItem(KEY) !== null
    } catch {
      return false
    }
  })()

  // El hogar entero: lo decide el gateway (`manage` entre los niveles que ESTE aparato puede usar: su
  // persona es dueña o administradora y el aparato tiene `home:admin`), la web no lo calcula por el rol.
  // Un miembro, lo suyo y lo común.
  const isAdmin = computed(() => levels.value.includes('manage'))

  // La casa de Home Assistant (#464): quien cuida del hogar, o un aparato que puede verla o controlarla.
  const canSeeCasa = computed(() => isAdmin.value || scopes.value.includes('home:read') || scopes.value.includes('home:control'))

  function save(): void {
    if (token.value && deviceId.value && user.value)
      write({ token: token.value, deviceId: deviceId.value, user: user.value, scopes: scopes.value, levels: levels.value }, remembered)
  }

  function signIn(
    newToken: string,
    newDeviceId: string,
    newUser: SessionUser,
    remember: boolean,
    newScopes: string[] = [],
    newLevels: string[] = [],
  ): void {
    token.value = newToken
    deviceId.value = newDeviceId
    user.value = newUser
    scopes.value = [...newScopes]
    levels.value = [...newLevels]
    remembered = remember
    save()
  }

  /** Lo que diga /auth/me (el rol puede haber cambiado desde otro sitio). */
  function setUser(newUser: SessionUser): void {
    user.value = newUser
    save()
  }

  /** Los scopes efectivos de este aparato, como los dé /auth/me (un cambio de rol los recorta). */
  function setScopes(newScopes: string[]): void {
    scopes.value = [...newScopes]
    save()
  }

  /** Los niveles que puede usar, como los dé /auth/me (un cambio de rol los recorta). */
  function setLevels(newLevels: string[]): void {
    levels.value = [...newLevels]
    save()
  }

  /** El token dejó de valer (401, 4200): se olvida solo el de esta pestaña. Entrar en otra lo provoca
   * (es el mismo dispositivo), y no puede borrar la sesión que esa acaba de guardar. */
  function signOut(): void {
    forget(token.value)
    vaciar()
  }

  /** La persona pulsa «Salir»: no queda ninguna sesión guardada (el navegador puede ser compartido). */
  function signOutAll(): void {
    forget()
    vaciar()
  }

  function vaciar(): void {
    token.value = null
    deviceId.value = null
    user.value = null
    scopes.value = []
    levels.value = []
  }

  return { token, deviceId, user, scopes, levels, isAdmin, canSeeCasa, signIn, setUser, setScopes, setLevels, signOut, signOutAll }
})
