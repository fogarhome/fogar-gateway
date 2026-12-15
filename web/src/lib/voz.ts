import { ApiError } from '@/api/http'
import type { VoiceConfig, VoiceProvider, VoiceResult, VoiceService, VoiceServiceUpdate, VoiceUpdate } from '@/api/voice'

// Ajustes → Voz: the rules and texts of the screen, apart from the component. Identifiers are the
// gateway's (English); what the person reads is Spanish.

/** What the form edits. Secrets are only ever typed here: an empty one means «keep the saved one». */
export interface VoiceForm {
  sttProvider: VoiceProvider
  sttUrl: string
  sttToken: string
  ttsProvider: VoiceProvider
  ttsUrl: string
  ttsToken: string
  fallback: boolean
  /** Live captions (`TRANSCRIBER_PARTIALS`). */
  partials: boolean
  endpointing: string
  elevenlabsKey: string
  elevenlabsVoice: string
}

export function formFrom(config: VoiceConfig): VoiceForm {
  return {
    sttProvider: config.stt.provider,
    sttUrl: config.stt.url,
    sttToken: '',
    ttsProvider: config.tts.provider,
    ttsUrl: config.tts.url,
    ttsToken: '',
    fallback: config.stt_fallback === 'elevenlabs',
    partials: config.stt.partials,
    endpointing: String(config.stt_endpointing_ms),
    elevenlabsKey: '',
    elevenlabsVoice: config.elevenlabs.tts_voice,
  }
}

/** The form with its secrets emptied (after a save, or on leaving the screen). */
export const withoutSecrets = (form: VoiceForm): VoiceForm => ({ ...form, sttToken: '', ttsToken: '', elevenlabsKey: '' })

// ---------------------------------------------------------------------------
// Transport
// ---------------------------------------------------------------------------

/** Why the key fields are off, and how to turn them on. */
export const HTTPS_HINT = 'Para cambiar claves, entra por HTTPS (fogar-gw access setup) o entra por la dirección *.ts.net del tailnet.'

/**
 * Whether a secret may travel from this page: HTTPS, this machine or the tailnet. Mirrors the
 * gateway's `login_transport_ok` by the page's address; the gateway decides by the real connection
 * (403 `insecure_transport`, handled too), so this only avoids offering what would be refused.
 */
export function secureTransport(where: { protocol: string; hostname: string }): boolean {
  if (where.protocol === 'https:') return true
  const host = where.hostname.replace(/^\[|\]$/g, '').toLowerCase()
  if (host === 'localhost' || host === '::1' || host.startsWith('127.')) return true
  if (host.endsWith('.ts.net') || host.startsWith('fd7a:115c:a1e0:')) return true
  const second = /^100\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(host)?.[1]
  return second !== undefined && Number(second) >= 64 && Number(second) <= 127
}

// ---------------------------------------------------------------------------
// Field rules
// ---------------------------------------------------------------------------

/** `null` when the address is fine (`host:port`, no scheme; the gateway checks it again). */
export function urlError(url: string): string | null {
  const text = url.trim()
  if (!text) return 'Escribe la dirección, como 127.0.0.1:8003.'
  if (text.includes('://')) return 'La dirección es host:puerto, sin ws:// ni http://.'
  return null
}

/** `null` when the pause is 0 (off) or 200–10000 ms. */
export function endpointingError(raw: string): string | null {
  const text = raw.trim()
  if (!/^\d{1,5}$/.test(text)) return 'Escribe un número de milisegundos: 0 (apagado) o de 200 a 10000.'
  const ms = Number(text)
  return ms === 0 || (ms >= 200 && ms <= 10_000) ? null : 'Tiene que ser 0 (apagado) o de 200 a 10000 ms.'
}

// ---------------------------------------------------------------------------
// The change
// ---------------------------------------------------------------------------

function service(saved: VoiceService, provider: VoiceProvider, url: string, token: string): VoiceServiceUpdate | undefined {
  if (provider !== 'fogar') return provider === saved.provider ? undefined : { provider }
  const address = url.trim()
  const changed = provider !== saved.provider || address !== saved.url || token !== ''
  if (!changed) return undefined
  return { provider, ...(address !== saved.url ? { url: address } : {}), ...(token ? { token } : {}) }
}

/**
 * What the form changes against what is saved, and only that: an omitted field keeps its saved value
 * (a secret included). `{}` means nothing to send. A secret is only sent when `secrets` allows it.
 */
export function buildUpdate(saved: VoiceConfig, form: VoiceForm, secrets: boolean): VoiceUpdate {
  const update: VoiceUpdate = {}
  // A pasted key often carries a trailing newline or space: what goes up (and what counts as typed) is trimmed.
  const secret = (value: string): string => (secrets ? value.trim() : '')
  const stt = service(saved.stt, form.sttProvider, form.sttUrl, secret(form.sttToken))
  if (stt) update.stt = stt
  const tts = service(saved.tts, form.ttsProvider, form.ttsUrl, secret(form.ttsToken))
  if (tts) update.tts = tts
  // The fallback only exists on top of the Fogar Transcriber; the gateway turns it off by itself otherwise.
  const fallback = form.fallback ? 'elevenlabs' : 'off'
  if (form.sttProvider === 'fogar' && fallback !== saved.stt_fallback) update.stt_fallback = fallback
  // Live captions only exist with the Fogar Transcriber (the gateway refuses the field otherwise); any role may change them.
  if (form.sttProvider === 'fogar' && form.partials !== saved.stt.partials) update.transcriber_partials = form.partials
  // The pause belongs to the transcription: with it off the field is not shown and counts for nothing.
  if (form.sttProvider !== 'off' && !endpointingError(form.endpointing) && Number(form.endpointing) !== saved.stt_endpointing_ms) {
    update.stt_endpointing_ms = Number(form.endpointing)
  }
  const voice = form.elevenlabsVoice.trim()
  const elevenlabs = {
    ...(secret(form.elevenlabsKey) ? { api_key: secret(form.elevenlabsKey) } : {}),
    ...(voice && voice !== saved.elevenlabs.tts_voice ? { tts_voice: voice } : {}),
  }
  if (Object.keys(elevenlabs).length) update.elevenlabs = elevenlabs
  return update
}

/**
 * Puts a proposed change (from `buildUpdate`, so without secrets) on top of a form: what the person
 * edited survives a reload of the saved config under it.
 */
export function applyChanges(form: VoiceForm, update: VoiceUpdate): VoiceForm {
  const next = { ...form }
  if (update.stt) {
    next.sttProvider = update.stt.provider
    if ('url' in update.stt && update.stt.url !== undefined) next.sttUrl = update.stt.url
  }
  if (update.tts) {
    next.ttsProvider = update.tts.provider
    if ('url' in update.tts && update.tts.url !== undefined) next.ttsUrl = update.tts.url
  }
  if (update.stt_fallback) next.fallback = update.stt_fallback === 'elevenlabs'
  if (update.transcriber_partials !== undefined) next.partials = update.transcriber_partials
  if (update.stt_endpointing_ms !== undefined) next.endpointing = String(update.stt_endpointing_ms)
  if (update.elevenlabs?.tts_voice !== undefined) next.elevenlabsVoice = update.elevenlabs.tts_voice
  return next
}

/** The services this change turns off (they were on): it asks first. */
export function turnsOff(saved: VoiceConfig, update: VoiceUpdate): ('stt' | 'tts')[] {
  return (['stt', 'tts'] as const).filter((kind) => update[kind]?.provider === 'off' && saved[kind].provider !== 'off')
}

/** The form's own mistakes, if any, so «Comprobar» and «Guardar» do not send what cannot work. */
export function formProblems(form: VoiceForm): { sttUrl?: string; ttsUrl?: string; endpointing?: string } {
  return {
    ...(form.sttProvider === 'fogar' && urlError(form.sttUrl) ? { sttUrl: urlError(form.sttUrl)! } : {}),
    ...(form.ttsProvider === 'fogar' && urlError(form.ttsUrl) ? { ttsUrl: urlError(form.ttsUrl)! } : {}),
    ...(form.sttProvider !== 'off' && endpointingError(form.endpointing) ? { endpointing: endpointingError(form.endpointing)! } : {}),
  }
}

// ---------------------------------------------------------------------------
// Texts
// ---------------------------------------------------------------------------

const PART: Record<string, string> = {
  stt: 'Transcripción',
  tts: 'Voz',
  stt_fallback: 'Reserva a ElevenLabs',
  stt_endpointing_ms: 'Pausa para cortar',
  transcriber_partials: 'Subtítulos en vivo',
  elevenlabs: 'ElevenLabs',
  config: 'Configuración',
}

const REASON: Record<string, string> = {
  ok: 'Responde.',
  pairing_required: 'Responde, pero pide emparejar.',
  invalid: 'El valor no es válido.',
  rejected: 'Rechazó la clave.',
  timeout: 'No contestó a tiempo.',
  unreachable: 'No responde.',
  token_required_for_new_url: 'Para una dirección nueva, escribe también su clave.',
}

/** The name of a checked part, in Spanish. */
export const partText = (part: string): string => (Object.hasOwn(PART, part) ? PART[part]! : part)

/** A result in one sentence: the gateway's own Spanish detail, else the reason in plain words. */
export function resultText(result: VoiceResult): string {
  if (result.detail) return result.detail
  return Object.hasOwn(REASON, result.reason) ? REASON[result.reason]! : result.ok ? 'Bien.' : 'No ha pasado la comprobación.'
}

/** The stable code of a failure: `{detail: {code}}`, a plain `detail` string (`owner_required`) or the kind. */
function codeOf(e: unknown): string {
  if (!(e instanceof ApiError)) return 'error'
  if (e.kind === 'network') return 'network'
  if (e.status === 401) return 'unauthorized'
  return typeof e.detail?.code === 'string' ? e.detail.code : e.message
}

const ERROR: Record<string, string> = {
  owner_required: 'Solo el dueño puede cambiar el servicio o la dirección.',
  insecure_transport: HTTPS_HINT,
  missing_scope: 'Este aparato no tiene permiso para cambiar la voz.',
  config_changed: 'Alguien cambió la configuración mientras editabas: la he recargado y he mantenido tus cambios; revísalos y guarda otra vez.',
  precondition_required: 'Falta la versión de la configuración. Recarga la página.',
  config_file_missing: 'Este gateway no tiene config.env (¿Docker?): la voz se cambia en el .env de compose.',
  config_invalid: 'El config.env tiene errores. Míralo con «fogar-gw config validate».',
  write_failed: 'No se pudo escribir la configuración. Míralo con «fogar-gw logs».',
  audit_unavailable: 'No se pudo apuntar en el registro, así que no se ha cambiado nada. Prueba otra vez en unos segundos.',
  rate_limited: 'Demasiado seguido. Espera unos 5 segundos y vuelve a probar.',
  restart_unsupported: 'Aquí el gateway no sabe reiniciarse solo. Reinícialo a mano con «fogar-gw restart».',
  restart_in_progress: 'Ya hay un reinicio en marcha. Espera a que el gateway vuelva.',
  unauthorized: 'Tu sesión ya no vale. Vuelve a entrar.',
  network: 'No llego al gateway. Comprueba la conexión y prueba otra vez.',
}

/** The fixed text of a failure by its code; never the server's own text. */
export function voiceError(e: unknown): string {
  const code = codeOf(e)
  return Object.hasOwn(ERROR, code) ? ERROR[code]! : 'No he podido hacerlo. Prueba otra vez en unos segundos.'
}

/** The text of a failed restart: its 429 is about restarting too soon, not about verifying or saving. */
export const restartError = (e: unknown): string => (isCode(e, 'rate_limited') ? 'Espera unos segundos antes de volver a reiniciar.' : voiceError(e))

export const isCode = (e: unknown, code: string): boolean => codeOf(e) === code

// ---------------------------------------------------------------------------
// Restart
// ---------------------------------------------------------------------------

export const RESTART_TIMEOUT_MS = 60_000

interface WaitOptions {
  intervalMs?: number
  timeoutMs?: number
  now?: () => number
  sleep?: (ms: number) => Promise<void>
  /** True when the screen is gone: stop asking. */
  cancelled?: () => boolean
}

/**
 * Asks for the config until the gateway has gone away and come back (or answers with nothing pending,
 * having restarted faster than the polling saw), and returns what it says. `null` on timeout or if
 * `cancelled`. Any failed answer counts as «down», except a 401: the session is gone, so it throws.
 */
export async function waitForRestart(read: () => Promise<VoiceConfig>, options: WaitOptions = {}): Promise<VoiceConfig | null> {
  const { intervalMs = 1000, timeoutMs = RESTART_TIMEOUT_MS, now = Date.now, sleep = (ms) => new Promise((r) => setTimeout(r, ms)), cancelled = () => false } = options
  const deadline = now() + timeoutMs
  let wentDown = false
  while (now() < deadline && !cancelled()) {
    try {
      const config = await read()
      if (wentDown || !config.pending_restart) return cancelled() ? null : config
    } catch (e) {
      if (isCode(e, 'unauthorized')) throw e
      wentDown = true
    }
    await sleep(intervalMs)
  }
  return null
}
