import type { ClientType, PairingState, ServiceState } from '@/api/types'

// Todos los textos de los valores del gateway, en un solo sitio (spec «Web en Vue»).
// Se completan bloque a bloque: motivos de cierre (17b), etapas (17c), errores de turno (17e)…

export const SERVICE_NAME = {
  orchestrator: 'OpenClaw',
  stt: 'Transcripción',
  tts: 'Voz de Fogar',
} as const

export const SERVICE_STATE: Record<ServiceState, string> = {
  CONNECTED: 'Conectado',
  RECONNECTING: 'Reconectando',
  DEGRADED: 'Caído',
}

export const PROVIDER: Record<string, string> = {
  fogar: 'Fogar',
  elevenlabs: 'ElevenLabs',
  off: 'Desactivado',
}

/** `fogar` is two different services: its own transcriber (STT) and its own speaker (TTS). */
const FOGAR_SERVICE: Record<string, string> = { stt: 'Fogar Transcriber', tts: 'Fogar Speaker' }

/** The provider of a service by kind (`stt`, `tts`, anything else keeps the generic text). */
export function providerLabel(kind: string, provider: string): string {
  return (provider === 'fogar' ? ownText(FOGAR_SERVICE, kind) : undefined) ?? label(PROVIDER, provider)
}

export const CLIENT_TYPE: Record<ClientType, string> = {
  ha: 'Home Assistant',
  esp32: 'ESP32',
  web: 'Web',
  app: 'App',
  screen: 'Pantalla',
}

export const PAIRING_STATE: Record<PairingState, string> = {
  open: 'Esperando',
  used: 'Emparejado',
  expired: 'Caducado',
  cancelled: 'Anulado',
}

/** Texto de un valor, o el valor tal cual si el gateway trae uno nuevo que la web aún no conoce. */
export function label(texts: Record<string, string>, value: string): string {
  return ownText(texts, value) ?? value
}

/**
 * El texto de `value` solo si es una clave propia de `texts`: un valor que llega del gateway como
 * `constructor` o `toString` no debe dar con los miembros de `Object.prototype`.
 */
export function ownText(texts: Record<string, string>, value: string): string | undefined {
  return Object.hasOwn(texts, value) ? texts[value] : undefined
}

/** Motivos de cierre de sesión (src/services/stats.py, CloseReason). */
export const CLOSE_REASON: Record<string, string> = {
  client_disconnect: 'Se fue el cliente',
  idle_timeout: 'Inactividad (5 min)',
  slow_client: 'Cliente lento',
  revoked: 'Acceso retirado',
  agent_revoked: 'Agente retirado',
  scope_revoked: 'Permiso retirado',
  shutdown: 'Apagado del gateway',
  error: 'Error',
  unknown: 'Desconocido',
}

/** Conexiones rechazadas antes de empezar (src/api/routes.py). */
export const HANDSHAKE_REJECTED: Record<string, string> = {
  invalid_key: 'Clave no válida o inactiva',
  timeout: 'Sin mensaje inicial a tiempo',
  invalid: 'Mensaje inicial no válido',
  too_large: 'Mensaje inicial demasiado grande',
  not_text: 'Mensaje inicial binario',
  agent: 'Agente no permitido',
}

/** Errores de turno (docs/client-protocol.md §9). */
export const TURN_ERROR: Record<string, string> = {
  orchestrator_unavailable: 'OpenClaw no está disponible',
  guest_not_allowed: 'Un invitado no puede hablar en la conversación de otra persona',
  orchestrator_send_failed: 'No se pudo enviar a OpenClaw',
  message_too_large: 'El mensaje es demasiado grande para OpenClaw',
  orchestrator_error: 'OpenClaw rechazó la pregunta',
  orchestrator_auth_failed: 'OpenClaw no puede usar el modelo: revisa su clave',
  orchestrator_model_unavailable: 'El modelo del agente no está disponible',
  orchestrator_rate_limited: 'El modelo está saturado o sin cuota: prueba más tarde',
  orchestrator_timeout: 'El modelo tardó demasiado en responder',
  orchestrator_agent_unavailable: 'Este agente ya no está disponible aquí',
  orchestrator_not_isolated: 'OpenClaw no separa las conversaciones: la del hogar está parada hasta separarlas',
  orchestrator_isolation_unknown: 'No sé si OpenClaw separa las conversaciones: la del hogar está parada',
  command_not_permitted: 'Las órdenes de OpenClaw (/…, !…) solo las puede escribir quien administra la casa',
  orchestrator_disconnected: 'OpenClaw se desconectó a mitad',
  turn_timeout: 'OpenClaw dejó de responder',
  turn_overflow: 'OpenClaw dejó de responder',
  turn_cancelled: 'Otro aparato paró la respuesta',
  turn_absorbed: 'OpenClaw lo juntó con otra respuesta',
  internal_error: 'Error interno del gateway',
}

/** Un código de error de turno en una frase; uno desconocido cuenta como `orchestrator_error` (§9). */
export const turnErrorText = (code: string): string => ownText(TURN_ERROR, code) ?? TURN_ERROR.orchestrator_error!

/** Errores de turno con los que la pregunta no llegó a OpenClaw: no vendrá al releer lo dicho. */
export const NOT_IN_OPENCLAW: ReadonlySet<string> = new Set([
  'orchestrator_unavailable',
  'guest_not_allowed',
  'orchestrator_send_failed',
  'message_too_large',
  'orchestrator_agent_unavailable',
  'orchestrator_not_isolated',
  'orchestrator_isolation_unknown',
  'command_not_permitted',
])

/** En qué está un turno (`turn_progress`, docs/client-protocol.md §5); la herramienta va aparte. */
export const TURN_PROGRESS: Record<string, string> = {
  preparing: 'Preparando…',
  thinking: 'Pensando…',
}

/** What the agent is doing, by tool name (OpenClaw's own tools and Fogar's families). An unknown
 * tool keeps its name: «Usando ha_call_service…». User-facing (es). */
export const TOOL_PROGRESS: Record<string, string> = {
  exec: 'Ejecutando un comando…',
  process: 'Revisando un proceso…',
  read: 'Leyendo un archivo…',
  write: 'Escribiendo un archivo…',
  edit: 'Editando un archivo…',
  apply_patch: 'Editando un archivo…',
  web_search: 'Buscando en la web…',
  web_fetch: 'Leyendo una página…',
  browser: 'Usando el navegador…',
  memory_search: 'Buscando en la memoria…',
  memory_get: 'Buscando en la memoria…',
  sessions_spawn: 'Pidiendo ayuda a otro agente…',
  image: 'Mirando una imagen…',
  pdf: 'Leyendo un PDF…',
  tts: 'Preparando la voz…',
  cron: 'Programando una tarea…',
  message: 'Enviando un mensaje…',
  toolsearch: 'Buscando herramientas…',
  tool_search: 'Buscando herramientas…',
  sessions_list: 'Mirando otras conversaciones…',
  sessions_history: 'Leyendo otra conversación…',
  sessions_send: 'Escribiendo a otra conversación…',
  session_status: 'Mirando el estado de la conversación…',
  agents_list: 'Mirando los agentes…',
  canvas: 'Usando el lienzo…',
  nodes: 'Usando un dispositivo…',
  gateway: 'Ajustando OpenClaw…',
}

/** A step of the tool stack (`turn_step`, docs/ui/tool-stack.md §4): the same gerund also once
 * finished, never «…». `tv_*` and `ha_*` go by prefix (`toolStack.ts`). User-facing (es). */
export const TOOL_STEP: Record<string, string> = {
  exec: 'Ejecutando un comando',
  process: 'Revisando un proceso',
  read: 'Leyendo un archivo',
  write: 'Escribiendo un archivo',
  edit: 'Editando un archivo',
  apply_patch: 'Editando un archivo',
  web_search: 'Buscando en la web',
  web_fetch: 'Leyendo una página',
  browser: 'Usando el navegador',
  memory_search: 'Buscando en la memoria',
  memory_get: 'Buscando en la memoria',
  sessions_spawn: 'Pidiendo ayuda a otro agente',
  image: 'Mirando una imagen',
  pdf: 'Leyendo un PDF',
  tts: 'Preparando la voz',
  cron: 'Programando una tarea',
  message: 'Enviando un mensaje',
  toolsearch: 'Buscando herramientas',
  tool_search: 'Buscando herramientas',
  sessions_list: 'Mirando otras conversaciones',
  sessions_history: 'Leyendo otra conversación',
  sessions_send: 'Escribiendo a otra conversación',
  session_status: 'Mirando el estado de la conversación',
  agents_list: 'Mirando los agentes',
  canvas: 'Usando el lienzo',
  nodes: 'Usando un dispositivo',
  gateway: 'Ajustando OpenClaw',
}

/** The kind of a step, for the stack's summary («memoria, tele y casa»). User-facing (es). */
export const TOOL_TYPE: Record<string, string> = {
  exec: 'comandos',
  process: 'procesos',
  read: 'archivos',
  write: 'archivos',
  edit: 'archivos',
  apply_patch: 'archivos',
  web_search: 'web',
  web_fetch: 'páginas',
  browser: 'navegador',
  memory_search: 'memoria',
  memory_get: 'memoria',
  sessions_spawn: 'otro agente',
  image: 'imágenes',
  pdf: 'PDF',
  tts: 'voz',
  cron: 'tareas',
  message: 'mensajes',
  toolsearch: 'herramientas',
  tool_search: 'herramientas',
  sessions_list: 'conversaciones',
  sessions_history: 'conversaciones',
  sessions_send: 'conversaciones',
  session_status: 'conversaciones',
  agents_list: 'agentes',
  canvas: 'lienzo',
  nodes: 'dispositivos',
  gateway: 'OpenClaw',
}

/** Modos de entrada y salida de una sesión. */
export const MODE: Record<string, string> = {
  audio: 'Voz',
  text: 'Texto',
  status: 'Estado',
}

/** Qué está haciendo una sesión ahora (`turn.kind`). */
export const TURN_KIND: Record<string, string> = {
  idle: 'En espera',
  normal: 'Respondiendo',
  push: 'Fogar habla',
}

/** Etapas de un turno (src/services/pipeline_tracker.py). */
export const STAGE: Record<string, string> = {
  transcription_partial: 'Transcripción parcial',
  transcription_final: 'Transcripción final',
  transcription_incomplete: 'Transcripción incompleta',
  llm_start: 'Pregunta a OpenClaw',
  llm_first_token: 'Primer token',
  llm_done: 'Respuesta completa',
  tts_start: 'Empieza la voz',
  tts_first_chunk: 'Primer audio',
  tts_done: 'Voz terminada',
  client_slow: 'Cliente lento',
  session_revoked: 'Acceso retirado',
  agent_revoked: 'Agente retirado',
  scope_revoked: 'Permiso retirado',
  session_end: 'Fin de la sesión',
}

/** Estado de una sesión guardada (`/system/sessions`). */
export const SESSION_STATUS: Record<string, string> = {
  active: 'Abierta',
  completed: 'Cerrada',
  error: 'Con error',
  // G-r7-5: `revoked` cubre la clave retirada y el agente retirado (4020); la lista no trae el motivo
  revoked: 'Clave o agente retirado',
}

/** Errores estables de la API de administración que la web explica (el `detail` de la respuesta). */
export const API_ERROR: Record<string, string> = {
  invalid_notify_device: 'Ese dispositivo ya no puede recibir los avisos (retirado, desactivado o no permitido). Elige otro.',
  invalid_timezone: 'El gateway no conoce esa zona horaria. Elige otra.',
}
