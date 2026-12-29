import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

// La sesión de esta web (4.0): el token de este navegador como dispositivo personal (de
// /auth/login) y quién es su persona. El token va como Bearer a /admin y /auth y como
// token al WebSocket; nunca se enseña.
export type Role = 'owner' | 'admin' | 'member'

/** Los permisos de un rol (services/authz/permissions.py del gateway). */
export type Permission =
  | 'house.view' | 'house.control' | 'house.open' | 'house.announce'
  | 'chat' | 'chat.approve' | 'chat.groups' | 'chat.delete'
  | 'people' | 'roles' | 'agents' | 'devices'
  | 'status' | 'audit' | 'settings'

const POR_DEFECTO: Permission[] = ['chat']
const INICIOS: [Permission, string][] = [
  ['status', '/'], ['chat', '/conversaciones'], ['house.view', '/casa'],
  ['people', '/personas'], ['devices', '/clientes'], ['settings', '/ajustes'],
]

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
  /** Los permisos de su rol que puede usar con este aparato (de /auth/login y /auth/me). Falta en una
   * sesión de antes: hasta que conteste /auth/me solo se enseña lo de cualquiera. */
  permissions?: Permission[]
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
  const permissions = ref<Permission[]>(Array.isArray(stored?.permissions) ? stored.permissions : POR_DEFECTO)
  let remembered = (() => {
    try {
      return localStorage.getItem(KEY) !== null
    } catch {
      return false
    }
  })()

  /** Lo decide el gateway con el rol y el aparato; la web no lo calcula por el nombre del rol. */
  const can = (permission: Permission): boolean => permissions.value.includes(permission)

  /** La primera pantalla que puede ver. */
  const inicio = computed(() => INICIOS.find(([p]) => can(p))?.[1] ?? '/dispositivos')

  function save(): void {
    if (token.value && deviceId.value && user.value)
      write({ token: token.value, deviceId: deviceId.value, user: user.value, permissions: permissions.value }, remembered)
  }

  function signIn(
    newToken: string,
    newDeviceId: string,
    newUser: SessionUser,
    remember: boolean,
    newPermissions: Permission[] = POR_DEFECTO,
  ): void {
    token.value = newToken
    deviceId.value = newDeviceId
    user.value = newUser
    permissions.value = [...newPermissions]
    remembered = remember
    save()
  }

  /** Lo que diga /auth/me (el rol puede haber cambiado desde otro sitio). */
  function setUser(newUser: SessionUser): void {
    user.value = newUser
    save()
  }

  /** Los permisos, como los dé /auth/me (un cambio de rol los cambia). */
  function setPermissions(nuevos: Permission[]): void {
    permissions.value = [...nuevos]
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
    permissions.value = POR_DEFECTO
  }

  return { token, deviceId, user, permissions, can, inicio, signIn, setUser, setPermissions, signOut, signOutAll }
})
