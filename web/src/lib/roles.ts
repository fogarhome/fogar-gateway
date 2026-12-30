import type { Ref } from 'vue'
import { ApiError } from '@/api/http'
import type { RolePermission, RoleRow, Roles, UserRow } from '@/api/types'
import { toast } from '@/lib/toasts'
import type { Permission } from '@/stores/session'

// Lo común de Personas y roles. Quien decide es el gateway: aquí solo se evita enseñar lo que daría 403.

export const MOTIVOS: Record<string, string> = {
  last_owner: 'Es el último dueño: el hogar siempre tiene uno. Haz dueño a otra persona antes.',
  owner_only: 'Eso solo lo puede hacer un dueño.',
  username_taken: 'Ese nombre de usuario ya existe.',
  agents_not_yours: 'Solo puedes dar agentes que tú tengas.',
  permissions_not_yours: 'Incluye permisos que tú no tienes.',
  beyond_you: 'Puede algo que tú no: que lo haga un dueño u otro administrador.',
  role_not_allowed: 'Tu rol no te deja hacer eso.',
  own_role: 'Tu propio rol lo cambia otra persona.',
  own_agents: 'Tus propios agentes los cambia otra persona.',
  agent_required: 'Tiene los agentes limitados y no tiene ninguno asignado. Elígelo en «Agentes que puede usar».',
  agent_not_allowed: 'El agente que la atiende tiene que ser uno de los que puede usar.',
  agent_is_personal: 'Ese agente es de otra persona: no se puede dar a nadie más.',
  agent_name_taken: 'Ya hay un agente con ese nombre en OpenClaw. Elige otro.',
  model_not_found: 'OpenClaw ya no usa ese modelo. Elige otro.',
  own_agent_only: 'Tiene un agente propio sin terminal: además solo puede usar los comunes que creó Fogar.',
  own_agent_exists: 'Ya tiene un agente propio.',
  own_agent_only_now: 'Mientras tanto le han dado un agente que no creó Fogar y puede abrir la terminal: con uno propio no puede tenerlo. Quítaselo antes en Personas.',
  user_leaving: 'Está de baja. Recupera antes a esa persona.',
  agent_leaving: 'Ese agente está eliminado. Recupéralo antes.',
  too_late: 'Ya ha pasado el plazo para recuperarlo.',
  agent_of_home: 'Es el agente de la casa. Aún no se puede cambiar desde aquí.',
  agent_default: 'Es el agente por defecto de OpenClaw. Pon otro allí antes.',
  agent_only_of_person: 'Es el único que tiene una persona. Dale otro antes en Personas.',
  agent_only_of_device: 'Es el único que puede usar un aparato. Dale otro antes en Clientes.',
  agent_not_ready: 'Ese agente aún se está preparando o está parado. Mira cómo está y prueba otra vez.',
  agent_not_managed: 'Ese agente no lo creó Fogar: se cambia en OpenClaw.',
  no_admin: 'OpenClaw no deja a Fogar crear ni cambiar agentes. Dale ese permiso y prueba otra vez.',
  orchestrator_unavailable: 'OpenClaw no responde ahora. Prueba otra vez cuando vuelva.',
  orchestrator_disconnected: 'Se cortó la conexión con OpenClaw. Mira cómo ha quedado y prueba otra vez.',
  orchestrator_timeout: 'OpenClaw no ha contestado a tiempo. Mira cómo ha quedado y prueba otra vez.',
  orchestrator_error: 'OpenClaw no lo ha aceptado. Mira sus registros.',
  owner_has_all_agents: 'Un dueño los tiene todos: no se le puede limitar.',
  user_changed: 'Alguien acaba de cambiar a esta persona. Mira cómo ha quedado y prueba otra vez.',
  device_changed: 'Alguien acaba de cambiar ese aparato. Prueba otra vez.',
  role_changed: 'Alguien acaba de cambiar ese rol. Mira cómo ha quedado y prueba otra vez.',
  role_not_found: 'Ese rol ya no existe.',
  role_name_taken: 'Ya hay un rol con ese nombre.',
  role_in_use: 'Hay gente con ese rol: pásala antes a otro.',
  rule_exists: 'Ya hay una regla para eso. Quítala antes si quieres cambiarla.',
  too_many_rules: 'Hay demasiadas reglas: quita alguna que no uses.',
  owner_has_no_rules: 'Un dueño puede con todo: no tiene reglas.',
  rule_not_found: 'Esa regla ya no estaba.',
  ha_unavailable: 'Home Assistant no está disponible ahora.',
  entity_not_found: 'Ese aparato ya no está en Home Assistant.',
  too_many_roles: 'Hay demasiados roles: borra alguno que no uses.',
  others_credential: 'La contraseña y las claves de cada persona solo las elige ella.',
}
export const motivoDe = (e: unknown) => (e instanceof ApiError ? MOTIVOS[e.message] : undefined)
const motivo = (e: unknown) => motivoDe(e) ?? 'Prueba otra vez.'

/** Hace un cambio y dice cómo ha ido. */
export async function intentar(ocupado: Ref<boolean>, cambio: () => Promise<unknown>, hecho: string): Promise<boolean> {
  if (ocupado.value) return false
  ocupado.value = true
  try {
    await cambio()
    toast('ok', hecho)
    return true
  } catch (e) {
    toast('bad', 'No he podido hacerlo', motivo(e))
    return false
  } finally {
    ocupado.value = false
  }
}

export const rolDe = (u: UserRow) => u.role_id ?? u.role
/** Lo que se manda para dar un rol. */
export const comoRol = (r: RoleRow) =>
  r.builtin ? { role: r.id as UserRow['role'], role_id: null } : { role: 'member' as const, role_id: r.id }

export const enumerar = (a: string[]) => (a.length < 2 ? a.join('') : `${a.slice(0, -1).join(', ')} y ${a.at(-1)}`)
const nombres = (ids: Permission[], todos: RolePermission[]) =>
  enumerar(todos.filter((p) => ids.includes(p.id)).map((p) => p.label.replace(/^./, (c) => c.toLowerCase())))

export function puede(r: RoleRow | undefined, todos: RolePermission[]): string {
  if (!r?.permissions.length) return 'Solo puede entrar y ver su cuenta.'
  return r.permissions.length === todos.length ? 'Puede hacerlo todo.' : `Puede ${nombres(r.permissions, todos)}.`
}

/** «Gana: … Pierde: …», o nada si queda igual. */
export function diferencia(antes: Permission[], ahora: Permission[], todos: RolePermission[]): string {
  const gana = nombres(ahora.filter((p) => !antes.includes(p)), todos)
  const pierde = nombres(antes.filter((p) => !ahora.includes(p)), todos)
  return [gana && `Gana: ${gana}.`, pierde && `Pierde: ${pierde}.`].filter(Boolean).join(' ')
}

/** Da o quita un permiso; al quitarlo se van los que lo necesitan. */
export function alternar(ids: Permission[], id: Permission, si: boolean, todos: RolePermission[]): Permission[] {
  let quedan = si ? [...ids, id] : ids.filter((p) => p !== id)
  for (const p of todos) if (p.requires && !quedan.includes(p.requires)) quedan = quedan.filter((x) => x !== p.id)
  return todos.filter((p) => quedan.includes(p.id)).map((p) => p.id)
}

/** Quien mira la pantalla y qué puede tocar. */
export class Yo {
  constructor(
    readonly id: string | undefined,
    readonly dueno: boolean,
    readonly permisos: Permission[],
    readonly agentes: string[] | null,
    readonly datos: Roles,
  ) {}
  tiene = (p: Permission) => this.permisos.includes(p)
  rol = (id: string) => this.datos.roles.find((r) => r.id === id)
  private llega = (r: RoleRow | undefined) => this.dueno || Boolean(r?.permissions.every(this.tiene))
  /** Nadie toca a quien puede más que él; a un dueño, solo otro. */
  toca = (u: UserRow) =>
    this.dueno ||
    (u.role !== 'owner' &&
      this.llega(this.rol(rolDe(u))) &&
      (this.agentes === null || Boolean(u.allowed_agents?.every((a) => a === u.own_agent?.id || this.agentes!.includes(a)))))
  /** A un administrador solo le cambia el rol o lo quita un dueño. */
  quita = (u: UserRow) => u.id !== this.id && this.toca(u) && (this.dueno || u.role !== 'admin')
  /** Los roles que puede dar; sin el permiso de roles, solo añade miembros. */
  daRoles = () =>
    this.datos.roles.filter((r) =>
      r.id === 'owner' ? this.dueno : this.llega(r) && (this.tiene('roles') || r.id === 'member'),
    )
  editaRol = (r: RoleRow, miRol: string | undefined) =>
    this.tiene('roles') && r.id !== 'owner' && r.id !== miRol && this.llega(r) && (this.dueno || r.id !== 'admin')
}
