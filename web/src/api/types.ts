import type { Permission } from '@/stores/session'
// Espejo de lo que devuelve el gateway. Fuente: src/api/admin_routes.py (_build_state),
// src/services/stats.py y src/services/bridge.py (snapshot). Si el gateway cambia, cambia aquí.

/** Estado interno de un servicio (src/services/reconnection.py, ConnectionState). */
export type ServiceState = 'CONNECTED' | 'RECONNECTING' | 'DEGRADED'

export interface ServiceSnapshot {
  state: ServiceState
  last_error: string | null
}

export interface SpeechServiceSnapshot extends ServiceSnapshot {
  provider: string // 'fogar' | 'elevenlabs' | 'off'
}

export type OutputMode = 'audio' | 'text' | 'status'

export interface LiveSession {
  session_id: string
  client_id: string
  client_name: string
  /** La conversación de la sesión (M19); `null` y `masked` si es privada de otra persona. */
  conversation?: { id: string; agent: string } | null
  masked?: boolean
  input_mode: 'audio' | 'text'
  output_mode: OutputMode[]
  started_at: string | null
  age_s: number
  turn: { kind: 'idle' | 'normal' | 'push'; since_s: number | null }
  turn_count: number
  sender: { pending_msgs: number; pending_bytes: number; peak_msgs: number; peak_bytes: number }
  push_backlog: { pending: number; peak: number }
  last_activity_s: number | null
  stt_state: ServiceState | null
  last_latencies: {
    llm_first_token_ms: number | null
    tts_first_chunk_ms: number | null
    turn_e2e_ms: number | null
  } | null
}

/** Con qué acceso está el gateway en OpenClaw (M19, `OrchestratorAccess.as_dict()`); sin secretos. */
export type OpenClawPairing = 'unknown' | 'not_required' | 'paired' | 'pending' | 'identity_required'

export interface OpenClawAccess {
  /** `null`: sin conexión, o OpenClaw no los anuncia (desconocidos, no «ninguno»). */
  scopes: string[] | null
  admin: boolean
  auth_method: 'shared_token' | 'device_token' | null
  pairing: OpenClawPairing
  pairing_request_id: string | null
  identity_error: string | null
  /** Público: identifica al gateway como dispositivo en OpenClaw. */
  device_id: string | null
  /** Con `pairing: "pending"`: el comando que lo aprueba en la máquina de OpenClaw (lo redacta el gateway). */
  approve_command: string | null
  /** Con `pairing: "identity_required"`: por qué, en una frase del gateway (la misma que la CLI). */
  identity_error_text: string | null
  /** Si OpenClaw aísla las conversaciones: sin ello no se atiende la del hogar; `null`, aún sin leer (falta en un gateway anterior). */
  home_isolation?: 'isolated' | 'not_isolated' | 'unknown' | null
}

export type HomeAssistantBridge =
  | { connected: false }
  | {
      connected: true
      device: { id: string; name: string }
      since: string
      ha_version: string | null
      integration_version: string | null
    }

export interface GatewayState {
  gateway: { started_at: string; uptime_s: number; version?: string } // version desde v1.29.0
  services: {
    orchestrator: ServiceSnapshot & Partial<OpenClawAccess>
    stt: SpeechServiceSnapshot
    tts: SpeechServiceSnapshot
  }
  totals: {
    sessions_opened: number
    sessions_closed: Record<string, number>
    handshake_rejected: Record<string, number>
    turns: { normal: number; push: number }
    turn_errors: Record<string, number>
    sessions_active: number
  }
  sessions: LiveSession[]
  /** El puente de Home Assistant (#457); un gateway anterior no lo manda. */
  home_assistant?: HomeAssistantBridge
  /** El anuncio mDNS (#472); un gateway anterior no lo manda. */
  mdns?: { state: string }
  /** El plugin Fogar y las herramientas de los aparatos (#480); un gateway anterior no lo manda. */
  tools?: ToolsState
}

/** `/system/access` (src/fogar_gateway/access.py, `Route`): las vías para llegar al gateway; una sola va `recommended`. */
export interface AccessRoute {
  kind: string
  url: string
  https: boolean
  status: string
  detail: string
  recommended: boolean
}
export interface AccessInfo {
  docker: boolean
  routes: AccessRoute[]
}

// Clientes: src/models/admin_schemas.py. `client_type` se valida solo al escribir (ClientType);
// al leer es texto libre por filas antiguas.
export type ClientType = 'ha' | 'esp32' | 'web' | 'app' | 'screen'

/** Lectura de un cliente: nunca lleva la clave, solo su huella `key_fp` (8 hex). */
export interface ClientResponse {
  id: string
  name: string
  key_fp: string
  is_active: boolean
  client_type: string | null
  default_agent: string | null
  allowed_agents: string[] | null // null = sin límite, [] = ninguno
  created_at: string
  /** 4.0: `null`, un aparato del hogar (emparejado); con valor, la sesión de esa persona. */
  user_id?: string | null
  /** Los permisos guardados: los que edita el PATCH. */
  scopes?: string[]
  /** Los que valen hoy: el rol de su persona puede dejar menos. */
  effective_scopes?: string[]
  /** Lo que sabe hacer (lo manda el propio aparato); solo se enseña. */
  capabilities?: string[] | null
  last_seen_at?: string | null
  /** #473: tiene alguna conexión viva ahora (/ws/stream, /ws/ha o /events) y desde cuándo. */
  connected?: boolean
  connected_since?: string | null
  stt_language: string
  stt_vad_thold: number
  tts_voice: string
  tts_speed: number
  output_mode: OutputMode[] | null
  silence_timeout_s: number
  push_enabled: boolean
  tool_calls_enabled: boolean
  /** #480: solo `GET /home/devices/{id}`; `null` si no declaró herramientas (o caducaron). */
  tools?: DeviceTools | null
}

/** Lo que el aparato ofrece al agente (#480): la familia, sus herramientas y si tiene `/events` abierto. */
export interface DeviceTools {
  family: string
  /** `enabled: false` = un admin la desactivó: ni se ofrece al agente ni se puede llamar. */
  tools: { name: string; confirm: boolean; level?: string; enabled?: boolean }[]
  online: boolean
}

/** `GET /home/tools/families`: una familia del hogar (`tv`) y el aparato que la tiene (`null` = libre). */
export interface ToolFamily {
  family: string
  device_id: string | null
  /** true = la eligió un admin; false = la tomó el primero que la declaró. */
  assigned: boolean
}

/** `GET /home/devices/{id}/profiles` (#480): un perfil personal del aparato y la persona enlazada. */
export interface DeviceProfile {
  id: string
  label: string
  seen_at: string
  /** El último catálogo del aparato lo incluía; `false`, el perfil desapareció y se conserva. */
  present: boolean
  user: { id: string; name: string } | null
}

/** `GET /home/tools/calls` (#480): una llamada de herramienta. Nunca lleva argumentos ni resultado. */
export interface ToolCallRow {
  id: number
  at: string
  conversation_id: string | null
  tool: string
  outcome: string
  ms: number
  device: { id: string; name: string } | null
  user: { id: string; name: string } | null
}

/** El bloque `tools` de `/system/state` (#480). */
export interface ToolsState {
  status: 'ok' | 'missing' | 'unknown' | 'error'
  version: string | null
  families: Record<string, string[]>
  unknown_tools: string[]
  devices: number
  /** La última versión publicada que conoce el gateway (sin preguntar a GitHub); antes de la 5.5, falta. */
  latest?: string | null
  /** La instalación en curso o la última (5.5); `null` si no ha habido. */
  job?: PluginJob | null
}

/** Una instalación del plugin Fogar (`tools.job` y `GET /system/orchestrator/plugin`). */
export interface PluginJob {
  version: string
  status: 'installing' | 'done' | 'failed'
  /** Solo con `failed`: `download_failed`, `too_large`, `checksum_mismatch`, `install_failed`… */
  reason?: string
  /** Con `consent_required`: lo que declara el paquete y no tiene el plugin instalado. */
  consent?: { tools: string[]; other: string[] }
  started_at: string
  finished_at?: string
}

/** Una versión publicada del plugin; `notes` es texto de GitHub: se pinta como texto, nunca como HTML. */
export interface PluginRelease {
  version: string
  published_at: string | null
  /** "" si la release no trae notas. */
  notes: string
}

/** `GET /system/orchestrator/agents`: lo más expuesto que permite la configuración de OpenClaw. */
export interface AgentExecution {
  agent: string
  terminal: 'none' | 'sandbox' | 'server' | 'node'
  files: 'none' | 'sandbox' | 'server'
}

/** `GET /system/orchestrator/plugin` (5.5). */
export interface PluginOverview {
  installed: string | null
  latest: string | null
  /** De la más nueva a la más vieja. */
  available: PluginRelease[]
  can_install: boolean
  /** Con `can_install: false`: `remote_orchestrator` u `openclaw_not_found`. */
  reason?: string
  job: PluginJob | null
  checked_at: string | null
  /** `github_unavailable`: la lista es la última que había. */
  warning?: string
}

/** Crear y rotar: la única vez que llega la clave. Nunca se guarda en un store de admin ni se loguea. */
export interface ClientWithKey extends ClientResponse {
  client_key: string
}

// Emparejamiento: src/api/pairing_routes.py. Códigos de 6 cifras, 10 min, hasta 5 abiertos.
export type PairingState = 'open' | 'used' | 'expired' | 'cancelled'

/** Plantilla de `POST /home/pairing`: los campos de crear un cliente, todos opcionales y sin clave. */
export type PairingTemplate = Partial<Omit<ClientResponse, 'id' | 'key_fp' | 'is_active' | 'created_at' | 'client_type' | 'scopes'>> & {
  client_type?: ClientType | null
  /** 5.0: los permisos que concede el código (un aparato del hogar llega como mucho a `home:read` y `home:control`). */
  scopes?: string[]
}

/** `GET /home/pairing` y `/{id}`: nunca lleva el código. */
export interface PairingSummary {
  id: string
  state: PairingState
  /** `cancelled` by failed attempts at `/pair` (#340), not by an admin. */
  burned: boolean
  expires_at: string
  client_id: string | null
  client_name: string | null
  template: PairingTemplate
}

/** `POST /home/pairing`: el código solo llega aquí. */
export interface PairingOpened extends PairingSummary {
  code: string
}

/** `/system/services/orchestrator`, `/system/services/transcriber`, `/system/services/tts`. */
export interface ServiceDetail {
  name: string
  provider?: string
  state: ServiceState
  connected_at: string | null
  reconnect_attempts: number
  last_error: string | null
}

/** `/ready`: sondea de verdad cada servicio. 503 (con este cuerpo) si cae OpenClaw. */
export interface ReadyResponse {
  status: 'ok' | 'degraded' | 'unavailable'
  services: Record<'orchestrator' | 'transcriber' | 'tts', 'ok' | 'unavailable'>
}

/** `POST /home/devices` (sin clave: la genera el gateway) y `PATCH` (solo lo que cambia). */
export type ClientInput = Partial<Omit<ClientResponse, 'id' | 'key_fp' | 'created_at'>>

// Sesiones en memoria: src/api/admin_routes.py (_session_summary, _session_detail).
export type SessionStatus = 'active' | 'completed' | 'error' | 'revoked'

export interface SessionSummary {
  session_id: string
  client_id: string
  status: SessionStatus
  input_mode: 'audio' | 'text'
  output_mode: OutputMode[]
  started_at: string
  ended_at: string | null
  turn_count: number
  last_latencies: { llm_first_token_ms: number | null; tts_first_chunk_ms: number | null; turn_e2e_ms: number | null }
}

export interface PipelineEventRecord {
  stage: string
  ts_ms: number
  /** Desde el evento anterior de la sesión. */
  elapsed_ms: number
  turn: number
  meta: Record<string, unknown>
}

export interface SessionDetail extends SessionSummary {
  summary: { turn_count: number; duration_s: number | null; avg_llm_first_token_ms: number | null; avg_turn_e2e_ms: number | null }
  events: PipelineEventRecord[]
}

export interface SessionList {
  active: number
  total: number
  sessions: SessionSummary[]
}

// Conversaciones (M19): src/api/conversation_routes.py. El gateway no guarda texto: título y mensajes
// los lee de OpenClaw en cada petición.
export type ConversationKind = 'default' | 'created'

export interface Conversation {
  id: string
  client_id: string
  client_name: string
  agent: string
  /** `default`: la del día; `created`: elegida o nueva. */
  kind: ConversationKind | string
  day: string | null
  created_at: string
  last_turn_at: string | null
  turn_count: number
  /** De OpenClaw; `null` si no lo tiene o no responde. */
  title: string | null
  /** 4.0: `null`, del hogar; con valor, privada de esa persona. */
  owner_user_id?: string | null
  /** Fuera de la lista (5.39): se sigue pudiendo abrir y escribir. */
  archived?: boolean
  /** Se está eliminando, o quedó sin confirmar (5.41): no admite mensajes. */
  deleting?: boolean
}

/** Un archivo de un mensaje. Con `error` no se puede ver, y sin `index` aún está llegando. */
export interface Attachment {
  index: number | null
  name: string
  mime: string
  size: number
  width?: number
  height?: number
  error?: string
  /** Solo en `turn_end`: el mensaje que lo lleva (un turno puede dejar archivos en varios). */
  message_id?: string
}

/** Un archivo al enviar: `data` es base64 sin prefijo. */
export interface OutgoingAttachment {
  name: string
  mime: string
  data: string
}

export interface ConversationMessage {
  /** El de OpenClaw (5.0): estable, también para la voz bajo demanda. */
  id?: string | null
  role: 'user' | 'assistant'
  text: string
  timestamp: string | null
  /** Solo en las del asistente (5.9): las herramientas que usó, sin duraciones (la pila reabierta). */
  steps?: Array<{ name: string | null; state: 'done' | 'failed'; detail?: string | null; input?: string | null; output?: string | null; at?: number }>
  /** Solo en los de una persona que mandó archivos. */
  attachments?: Attachment[] | null
}

/** `GET /conversations/{id}` (5.0): la conversación con su estado en vivo. */
export interface ConversationLive extends Conversation {
  /** El turno en curso (su `turn_start` de /events más el texto que lleva), o null. */
  turn: ({ turn_id: string; origin?: 'user' | 'push'; text: string; steps?: Array<Record<string, unknown>>; [key: string]: unknown }) | null
  /** Sus mensajes pendientes, como los `message` de /events. */
  pending: Array<Record<string, unknown>>
  /** El último id de /events que incluye: lo que llegue con id ≤ as_of ya está aquí. */
  as_of: number
}

export interface ConversationMessages {
  conversation_id: string
  messages: ConversationMessage[]
  has_more: boolean
}

/** `GET /conversations/agents`: con qué agentes puede empezar el panel y cuál tocaría sin elegir. */
export interface ConversationAgents {
  agents: string[]
  default: string | null
}

// ── Hogar y personas (4.0) ─────────────────────────────────────────────────

export type UserRole = 'owner' | 'admin' | 'member'

/** Un permiso que se le puede dar a un rol (`GET /home/roles`). */
export interface RolePermission {
  id: Permission
  group: string
  label: string
  hint: string
  /** Sin ese otro, no sirve. */
  requires: Permission | null
}

export interface RoleRow {
  /** `owner`, `admin` y `member`, los de serie; uno propio, el suyo. */
  id: string
  name: string
  builtin: boolean
  /** Uno de serie que no está como venía. */
  adjusted: boolean
  permissions: Permission[]
  people: number
}

export interface Roles {
  permissions: RolePermission[]
  roles: RoleRow[]
}

export interface UserRow {
  id: string
  username: string
  display_name: string
  role: UserRole
  /** Su rol propio; entonces `role` es `member`. */
  role_id: string | null
  /** El suyo; `null`, el de lo común. */
  agent: string | null
  /** Los que puede usar; `null`, todos. */
  allowed_agents: string[] | null
  is_active: boolean
  created_at: string
  /** El que la atiende de verdad (el suyo, el del hogar o la cascada). */
  effective_agent: string | null
  /** Lo comparte con otra persona: su memoria es común aunque las conversaciones sean privadas. */
  agent_shared: boolean | null
  /** El que Fogar creó para esta persona, sin terminal; un gateway anterior no lo manda. */
  own_agent?: OwnAgent | null
  /** Aún no ha elegido la suya: `at_login`, al entrar; `from_device`, desde un aparato donde ya entró. */
  must_change_password?: 'at_login' | 'from_device' | null
  /** De baja desde entonces, y cuándo se borra. Mientras, no entra y se puede recuperar. */
  left_at?: string | null
  purge_at?: string | null
  /** Las que se guardan; solo de quien está de baja. */
  private_conversations?: number | null
}

export interface OwnAgent {
  id: string
  state: 'pending' | 'ready'
  /** Por qué está parado; `null`, en ello (o listo). */
  reason: string | null
  model: string | null
}

/** Lo que un agente creado por Fogar puede usar; siempre al menos uno. */
export type ToolGroup = 'web' | 'home' | 'tv' | 'reminders'

/** Crear uno propio: sin `id`, el usuario de su persona; sin `model`, el de OpenClaw por defecto. */
export interface OwnAgentInput {
  id?: string
  name?: string
  model?: string | null
  tools?: ToolGroup[]
}

export interface AgentState {
  id: string
  state: 'pending' | 'ready'
  reason: string | null
}

/** Un agente de OpenClaw visto desde Fogar (`GET /home/agents`). */
export interface AgentRow extends Omit<AgentExecution, 'agent'> {
  id: string
  name: string | null
  /** El de OpenClaw por defecto. */
  default: boolean
  model: string | null
  /** `unmanaged`: no lo creó Fogar y solo se enseña. */
  kind: 'own' | 'common' | 'unmanaged'
  /** De quién es; `null` también si su persona ya no está. */
  user_id: string | null
  state: 'pending' | 'ready' | null
  reason: string | null
  tools: ToolGroup[] | null
  /** Quién puede usarlo ahora mismo: nadie mientras no está listo. */
  people: string[]
  /** Los aparatos de la casa pueden usarlo ahora mismo. */
  household: boolean
  /** Eliminado desde entonces, y cuándo se borra. Mientras, no contesta y se puede recuperar. */
  left_at?: string | null
  purge_at?: string | null
  /** Se fue con su persona: se recupera al recuperarla a ella. */
  with_person?: boolean
  /** Por qué no se puede eliminar, y de qué persona o aparato es el único. */
  stays?: { reason: 'agent_of_home' | 'agent_default' | 'agent_only_of_person' | 'agent_only_of_device'; name: string | null } | null
}

export interface AgentModels {
  default: string | null
  models: string[]
}

/** Un ajuste de todo OpenClaw: como está (`null`, sin poner) y como lo propone Fogar. */
export interface IsolationSetting {
  key: string
  current: unknown
  proposed: unknown
}
export interface Isolation {
  settings: IsolationSetting[]
  /** OpenClaw ya usa lo que tiene guardado. */
  applied: boolean
  /** Si con esto se atiende la conversación del hogar (falta en un gateway anterior). */
  home?: 'isolated' | 'not_isolated' | 'unknown'
}

export interface UserInput {
  username?: string
  display_name?: string
  password?: string
  role?: UserRole
  role_id?: string | null
  agent?: string | null
  /** Al dar de alta, esto (`null` son todos) o `own_agent`. */
  allowed_agents?: string[] | null
  own_agent?: OwnAgentInput
  is_active?: boolean
}

export interface Home {
  id: string
  name: string
  agent: string | null
  /** El dispositivo de avisos del hogar; `null`, ninguno. */
  notify_client_id?: string | null
  /** Nombre IANA (`Europe/Madrid`); `null`, sin elegir. */
  timezone?: string | null
}

export interface MyDevice {
  id: string
  name: string
  client_type: string | null
  created_at: string
  last_seen_at: string | null
  /** Falso si un administrador lo desactivó (sin retirarlo). */
  is_active?: boolean
  /** Recibe avisos (push); sin ellos no vale como dispositivo de avisos. */
  push_enabled?: boolean
  /** Lo que sabe reproducir (de su ficha); `null`, sin fijar. */
  output_mode?: OutputMode[] | null
  /** Este navegador. */
  current: boolean
}

/** `GET`/`PATCH /auth/me`: quién soy y dónde suenan mis avisos. */
export interface Me {
  user: { id: string; username: string; display_name: string; role: UserRole }
  home: { id: string; name: string } | null
  device: MyDevice | null
  /** Los permisos de mi rol que puedo usar con este aparato. */
  permissions?: Permission[]
  /** Mi dispositivo de avisos (uno de mis aparatos personales); `null`, ninguno. */
  notify_client_id: string | null
}

// La casa de Home Assistant (#462): lo que sirve GET /home/ha/stream. Solo lectura; los atributos
// llegan ya filtrados por el gateway.
export type HaStatus = 'disconnected' | 'syncing' | 'ready' | 'unavailable' | 'auth_invalid' | 'disabled'

export interface HaSummary {
  type: 'status'
  status: HaStatus
  ha_version: string | null
  synced_at: string | null
  counts: { floors: number; areas: number; devices: number; entities: number }
}

export interface HaFloor {
  floor_id: string
  name: string
  level: number | null
  icon: string | null
}

export interface HaArea {
  area_id: string
  name: string
  floor_id: string | null
  icon: string | null
}

export interface HaDevice {
  id: string
  name: string | null
  area_id: string | null
  manufacturer: string | null
  model: string | null
}

export interface HaLabel {
  label_id: string
  name: string
  color: string | null
}

export interface HaEntity {
  entity_id: string
  name: string | null
  domain: string
  device_class: string | null
  area_id: string | null
  device_id: string | null
  labels: string[]
  /** `null`: la entidad está en el registro pero HA no le da estado. */
  state: string | null
  last_changed: string | null
  attributes: Record<string, unknown>
  /** `null`: no se sabe (el usuario de HA no puede leer la exposición a Assist). */
  exposed: boolean | null
  hidden: boolean
  entity_category: string | null
  platform?: string | null
  /** El id interno de HA: no cambia al renombrarla. */
  registry_id?: string | null
}

export interface HaSnapshot {
  type: 'snapshot'
  as_of: string
  floors: HaFloor[]
  areas: HaArea[]
  devices: HaDevice[]
  entities: HaEntity[]
  labels: HaLabel[]
}

export interface HaStateEvent {
  type: 'state'
  entity_id: string
  state?: string
  last_changed?: string | null
  attributes?: Record<string, unknown>
  removed?: boolean
}

/** El ajuste de una entidad cambió: lo que dicen `/home/ha/controls` y `/home/ha/policies` puede ser otro. */
export interface HaControlsEvent {
  type: 'controls'
}

export type HaStreamEvent = HaSummary | HaSnapshot | HaStateEvent | HaControlsEvent

// Control de la casa (#464): src/fogar_gateway/api/ha_control_routes.py.
export type HaDecision = 'allow' | 'confirm' | 'deny'

/** Una acción del catálogo sobre una entidad, con lo que la política decide para quien llama. */
export interface HaControl {
  action: string
  level: 'everyday' | 'delicate'
  decision: HaDecision
  /** Solo con `deny`: `not_exposed`, `delicate_requires_admin`, `entity_blocked`, `house_rule`, `policy_error`, `missing_scope`. */
  reason: string | null
}

/** `GET /home/ha/controls`: `entity_id` → sus acciones. Una entidad sin acciones no está. */
export type HaControls = Record<string, HaControl[]>

export type HaPolicyMode = 'all_delicate' | 'blocked' | 'everyday'

/** Quién hizo algo en la casa: la máquina (`X-Admin-Token`, la CLI) o un aparato. */
export type HaActor = 'machine' | 'device'

/** `GET /home/ha/policies`: el ajuste de una entidad. `known: false` = un modo que este gateway no reconoce (cuenta como `blocked`). */
export interface HaPolicy {
  entity_id: string
  mode: string
  known: boolean
  updated_at: string
  /** Quién lo puso: la máquina (CLI) o un aparato. */
  updated_by_actor: HaActor
  /** El aparato, si lo fue y sigue existiendo: `null` con `updated_by_actor: "device"` = un aparato borrado. */
  updated_by: { id: string; name: string } | null
}

/** `GET /home/ha/policies`. Las dos listas son de la casa de ahora (vacías sin copia de Home Assistant). */
export interface HaPolicies {
  policies: HaPolicy[]
  /** Las que admiten `everyday` («Cotidiana»): piden permiso solo porque Fogar no sabe qué hacen. */
  classifiable: string[]
  /** Las que piden permiso por eso y no tienen un ajuste que valga. */
  unclassified: string[]
}

/** `GET /home/ha/actions`: una fila del registro. `actor` dice si fue la máquina; `device: null` con `actor: "device"` = un aparato que ya no existe. */
export interface HaActionRow {
  id: number
  at: string
  entity_id: string
  action: string
  outcome: string
  reason: string | null
  actor: HaActor
  device: { id: string; name: string } | null
  user: { id: string; name: string } | null
}

/** Una regla de la casa (`/home/ha/rules`): de una persona o de un rol, sobre qué, y si puede o no. */
export interface HaRule {
  id: string
  user_id: string | null
  role: string | null
  target: 'entity' | 'device' | 'area_domain' | 'area' | 'domain' | 'all'
  entity_id: string | null
  registry_id: string | null
  device_id: string | null
  area_id: string | null
  domain: string | null
  effect: 'allow' | 'deny'
}
export type HaRuleInput = Pick<HaRule, 'target' | 'effect'> & Partial<Pick<HaRule, 'user_id' | 'role' | 'entity_id' | 'area_id' | 'domain'>>

/** `GET /home/ha/rules/reach`: qué puede tocar hoy una persona o un rol, con todo contado. */
export interface HaReach {
  can: string[]
  cannot: string[]
  /** Tiene alguna prohibición: tampoco escenas, grupos ni enchufes. */
  restricted: boolean
  /** Sus reglas le dejan escribir en las conversaciones del hogar. */
  speaks: boolean
}

/** Lo que pide un control: la acción y sus parámetros. */
export interface HaOrder {
  action: string
  params?: Record<string, unknown>
}
