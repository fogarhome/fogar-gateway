import type { Permission } from '@/stores/session'
import { api } from './http'
import type {
  AccessInfo,
  AgentExecution,
  AgentModels,
  AgentRow,
  AgentState,
  ClientInput,
  Home,
  Me,
  MyDevice,
  OutgoingAttachment,
  OwnAgentInput,
  ToolGroup,
  Isolation,
  UserInput,
  UserRow,
  RoleRow,
  Roles,
  ClientResponse,
  ClientWithKey,
  Conversation,
  ConversationAgents,
  ConversationLive,
  ConversationMessages,
  PairingOpened,
  PairingSummary,
  PairingTemplate,
  ReadyResponse,
  ServiceDetail,
  SessionDetail,
  SessionList,
} from './types'

// Una función por endpoint que usa la web.

export const getOrchestratorStatus = () => api<ServiceDetail>('/system/services/orchestrator')
/** Hace un sondeo real del transcriptor: solo al entrar en Estado y al comprobar servicios. */
export const getTranscriberStatus = () => api<ServiceDetail>('/system/services/transcriber')
export const getTtsStatus = () => api<ServiceDetail>('/system/services/tts')
/** Las vías de acceso, verificadas (puede tardar unos segundos: sondea cada una). */
export const getAccess = () => api<AccessInfo>('/system/access', { timeoutMs: 20_000 })
export const reconnectOrchestrator = () => api<{ accepted: boolean }>('/system/services/orchestrator/reconnect', { method: 'POST' })
/** Sondea los tres servicios de verdad (puede tardar): solo al pulsar «Comprobar servicios». */
export const getReady = () => api<ReadyResponse>('/ready', { okStatuses: [503], timeoutMs: 20_000 })

const json = (body: unknown) => JSON.stringify(body)
const enc = encodeURIComponent

export const listClients = () => api<ClientResponse[]>('/home/devices')
export const getClient = (id: string) => api<ClientResponse>(`/home/devices/${enc(id)}`)
/** La única respuesta, con la de rotar, que trae la clave: no se guarda en ningún store. */
export const createClient = (body: ClientInput) => api<ClientWithKey>('/home/devices', { method: 'POST', body: json(body) })
export const updateClient = (id: string, body: ClientInput) =>
  api<ClientResponse>(`/home/devices/${enc(id)}`, { method: 'PATCH', body: json(body) })
/** Dice `text` por un aparato de la casa (`home:announce`); el gateway puede sondear antes la voz, hasta 5 s. */
export const sayThrough = (id: string, text: string) =>
  api<{ ok: true }>(`/home/devices/${enc(id)}/say`, { method: 'POST', body: json({ text }), timeoutMs: 15_000 })
export const deleteClient = (id: string) => api<void>(`/home/devices/${enc(id)}`, { method: 'DELETE' })
export const rotateClientKey = (id: string) => api<ClientWithKey>(`/home/devices/${enc(id)}/rotate-key`, { method: 'POST' })

export const listSessions = () => api<SessionList>('/system/sessions')
export const getSession = (id: string) => api<SessionDetail>(`/system/sessions/${enc(id)}`)

/** El código solo llega aquí: no se guarda ni se registra. */
export const openPairing = (template: PairingTemplate = {}) =>
  api<PairingOpened>('/home/pairing', { method: 'POST', body: json(template) })
export const getPairing = (id: string) => api<PairingSummary>(`/home/pairing/${enc(id)}`)
export const listPairings = () => api<PairingSummary[]>('/home/pairing')
/** `keepalive`: el DELETE sigue en vuelo aunque la pestaña se cierre (`pagehide`). */
export const cancelPairing = (id: string, keepalive?: boolean) =>
  api<void>(`/home/pairing/${enc(id)}`, { method: 'DELETE', ...(keepalive ? { keepalive } : {}) })

/** Las de la lista o, con `archived`, solo las archivadas. */
export const listConversations = (archived = false) => api<Conversation[]>(`/conversations${archived ? '?archived=true' : ''}`)
/** En una de la casa vale para todos. */
export const archiveConversation = (id: string, archived: boolean) =>
  api<void>(`/conversations/${enc(id)}/archive`, { method: archived ? 'PUT' : 'DELETE' })
/** Del todo y sin vuelta atrás. Puede tardar minutos; cortar la petición no lo para. */
export const deleteConversation = (id: string) =>
  api<void>(`/conversations/${enc(id)}`, { method: 'DELETE', timeoutMs: 300_000 })
/** Los bytes de un archivo de un mensaje (un `<img src>` no manda el Bearer). */
export const getAttachment = (id: string, messageId: string, index: number) =>
  api<Blob>(`/conversations/${enc(id)}/messages/${enc(messageId)}/attachments/${index}`, { blob: true, timeoutMs: 60_000 })
/** Lo dicho, de OpenClaw: 503 `orchestrator_unavailable` si no responde, 502 `orchestrator_error` si lo rechaza. */
export const getConversationMessages = (id: string, limit = 200) =>
  api<ConversationMessages>(`/conversations/${enc(id)}/messages?limit=${limit}`, { timeoutMs: 20_000 })
export const getConversationAgents = () => api<ConversationAgents>('/conversations/agents')
/** Dónde ejecuta comandos y abre archivos cada agente de OpenClaw. */
export const getAgentsExecution = async () => (await api<{ agents: AgentExecution[] }>('/system/orchestrator/agents')).agents
export const getConversationLive = (id: string) => api<ConversationLive>(`/conversations/${enc(id)}`)
/** El `202` puede tardar hasta TURN_TIMEOUT_S (120 s) si /v1 ocupa la conversación, y con archivos otros 130 s subirlos: rendirse antes duplica al reenviar. */
export const postMessage = (id: string, text: string, interrupt = false, attachments: OutgoingAttachment[] = []) =>
  api<{ message_id: string }>(`/conversations/${enc(id)}/messages`, {
    method: 'POST',
    body: json({ text, interrupt, ...(attachments.length ? { attachments } : {}) }),
    timeoutMs: attachments.length ? 270_000 : 130_000,
  })
/** Con `turnId` (el `turn_id` de /events), solo ese turno: si ya acabó, no para nada. */
export const cancelTurn = (id: string, turnId?: string) =>
  api<{ cancelled: boolean }>(`/conversations/${enc(id)}/cancel`, {
    method: 'POST',
    ...(turnId ? { body: json({ turn_id: turnId }) } : {}),
  })
export const withdrawMessage = (id: string, messageId: string) =>
  api<void>(`/conversations/${enc(id)}/messages/${enc(messageId)}`, { method: 'DELETE' })
/** The pending approvals of a conversation (docs/client-protocol.md §20), shaped like `approval_requested`. */
export const getApprovals = (id: string) => api<unknown[]>(`/conversations/${enc(id)}/approvals`)
/** Every pending approval this device can see, across conversations (§20): the inbox. */
export const getAllApprovals = () => api<unknown[]>('/approvals')
/** Answers an approval; the result reaches everyone as `approval_resolved`. */
export const answerApproval = (approvalId: string, decision: 'approve' | 'deny') =>
  api<{ id: string; decision: string }>(`/approvals/${enc(approvalId)}`, {
    method: 'POST',
    body: json({ decision }),
  })
/** Conversación nueva del panel web; sin agente, el que toque por defecto. */
export const createConversation = (agent: string | null) =>
  api<Conversation>('/conversations', { method: 'POST', body: json(agent ? { agent } : {}) })

// Personas y hogar (4.0): /home/users y /home son de dueños y administradores.
export const listUsers = () => api<UserRow[]>('/home/users')
export const createUser = (body: UserInput) => api<UserRow>('/home/users', { method: 'POST', body: json(body) })
export const getAgentModels = () => api<AgentModels>('/home/users/agent-models')
export const retryAgent = (id: string) => api<UserRow>(`/home/users/${enc(id)}/agent/retry`, { method: 'POST' })
// Los agentes (permiso «Crear, cambiar y eliminar agentes»). Crear y cambiar esperan a OpenClaw.
const ESPERA_OPENCLAW = 60_000
export const listAgents = async () => (await api<{ agents: AgentRow[] }>('/home/agents', { timeoutMs: 20_000 })).agents
/** Uno común; nace `pending` y nadie lo usa hasta que esté `ready`. */
export const createAgent = (body: OwnAgentInput & { id: string; name: string }) =>
  api<AgentState>('/home/agents', { method: 'POST', body: json(body), timeoutMs: ESPERA_OPENCLAW })
/** Con `tools` vuelve a `pending` hasta comprobarlo; nombre y modelo no lo paran. */
export const updateAgent = (id: string, body: { name?: string; model?: string; tools?: ToolGroup[] }) =>
  api<AgentState>(`/home/agents/${enc(id)}`, { method: 'PATCH', body: json(body), timeoutMs: ESPERA_OPENCLAW })
export const retryManagedAgent = (id: string) => api<AgentState>(`/home/agents/${enc(id)}/retry`, { method: 'POST' })
/** Se puede recuperar durante 30 días; repetirlo no mueve la fecha. */
export const deleteAgent = (id: string) => api<void>(`/home/agents/${enc(id)}`, { method: 'DELETE', timeoutMs: ESPERA_OPENCLAW })
export const recoverAgent = (id: string) =>
  api<AgentState>(`/home/agents/${enc(id)}/recover`, { method: 'POST', timeoutMs: ESPERA_OPENCLAW })
/** Uno propio para quien ya existe: deja los que tenía, salvo los comunes. */
export const createOwnAgent = (userId: string, body: OwnAgentInput) =>
  api<UserRow>(`/home/users/${enc(userId)}/agent`, { method: 'POST', body: json(body), timeoutMs: ESPERA_OPENCLAW })
const ISOLATION = '/system/orchestrator/isolation'
export const getIsolation = () => api<Isolation>(ISOLATION)
export const setIsolation = () => api<Isolation>(ISOLATION, { method: 'POST', body: json({ confirm: true }), timeoutMs: 60_000 })
export const updateUser = (id: string, body: UserInput) =>
  api<UserRow>(`/home/users/${enc(id)}`, { method: 'PATCH', body: json(body) })
/** Dar de baja: deja de entrar ya, y se puede recuperar durante 30 días. */
export const deleteUser = (id: string) => api<void>(`/home/users/${enc(id)}`, { method: 'DELETE', timeoutMs: ESPERA_OPENCLAW })
export const recoverUser = (id: string) =>
  api<UserRow>(`/home/users/${enc(id)}/recover`, { method: 'POST', timeoutMs: ESPERA_OPENCLAW })
export const listRoles = () => api<Roles>('/home/roles')
export const createRole = (body: { name: string; permissions: Permission[] }) =>
  api<RoleRow>('/home/roles', { method: 'POST', body: json(body) })
export const updateRole = (id: string, body: { name?: string; permissions?: Permission[] }) =>
  api<RoleRow>(`/home/roles/${enc(id)}`, { method: 'PATCH', body: json(body) })
/** Borra uno propio; a uno de serie lo deja como venía. */
export const deleteRole = (id: string) => api<void>(`/home/roles/${enc(id)}`, { method: 'DELETE' })
export const getHome = () => api<Home>('/home')
/** `notify_client_id`: el dispositivo de avisos del hogar (`null` lo quita); 422 `invalid_notify_device` si no vale. `timezone`: 422 `invalid_timezone`. */
export const updateHome = (body: Partial<Pick<Home, 'name' | 'agent' | 'notify_client_id' | 'timezone'>>) =>
  api<Home>('/home', { method: 'PATCH', body: json(body) })

// Lo mío (cualquiera): quién soy, mis dispositivos con sesión y dónde suenan mis avisos.
export const getMe = () => api<Me>('/auth/me')
/** Solo uno de mis aparatos personales activos; 422 `invalid_notify_device` si no vale. */
export const updateMe = (body: { notify_client_id: string | null }) =>
  api<Me>('/auth/me', { method: 'PATCH', body: json(body) })
export const listMyDevices = () => api<MyDevice[]>('/auth/devices')
/** La mía, con la actual (la de otra persona no la pone nadie: solo la máquina, si la olvida). 403 `invalid_current_password`, 422 `password_unchanged`, 429 `too_many_attempts`. */
export const changeMyPassword = (current: string, nueva: string) =>
  api<void>('/auth/me/password', { method: 'PUT', body: json({ current_password: current, new_password: nueva }) })
/** Retirar otro aparato mío exige mi contraseña actual (403 `invalid_current_password`, 429 `too_many_attempts`); este, no. */
export const retireMyDevice = (id: string, currentPassword?: string) =>
  api<void>(`/auth/devices/${enc(id)}`, {
    method: 'DELETE',
    ...(currentPassword === undefined ? {} : { body: json({ current_password: currentPassword }) }),
  })
