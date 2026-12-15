import { api } from './http'

// The voice settings (phase 1): src/fogar_gateway/api/config_routes.py. The gateway never sends a
// secret: only whether each one is set (`*_set`). A secret that is not in a body keeps what is saved.

export type VoiceProvider = 'fogar' | 'elevenlabs' | 'off'

export interface VoiceService {
  provider: VoiceProvider
  /** `host:port`; kept in the file even when the provider is not `fogar`. */
  url: string
  token_set: boolean
}

export interface VoiceConfig {
  /** `partials`: live captions (`TRANSCRIBER_PARTIALS`); it only matters with the Fogar Transcriber. */
  stt: VoiceService & { partials: boolean }
  tts: VoiceService
  stt_fallback: 'elevenlabs' | 'off'
  /** 0 = off, else 200–10000. */
  stt_endpointing_ms: number
  elevenlabs: { api_key_set: boolean; tts_voice: string }
  /** The saved file differs from what the running gateway started with. */
  pending_restart: boolean
  etag: string | null
}

/** A proposed change: every field is optional and an omitted one keeps what is saved. */
export type VoiceServiceUpdate =
  | { provider: 'fogar'; url?: string; token?: string }
  | { provider: 'elevenlabs' }
  | { provider: 'off' }

export interface VoiceUpdate {
  stt?: VoiceServiceUpdate
  tts?: VoiceServiceUpdate
  stt_fallback?: 'elevenlabs' | 'off'
  stt_endpointing_ms?: number
  /** Only valid while the proposed STT is `fogar` (otherwise 422 for the part `transcriber_partials`). */
  transcriber_partials?: boolean
  elevenlabs?: { api_key?: string; tts_voice?: string }
}

/** One checked part. `detail` is a Spanish sentence without secrets (the gateway scrubs it). */
export interface VoiceResult {
  part: string
  ok: boolean
  reason: string
  detail: string
}

/** What a verify or a refused save says: the parts, or only «a value is not valid» (the framework's 422). */
export type VoiceOutcome = { kind: 'results'; ok: boolean; results: VoiceResult[] } | { kind: 'invalid' }

export type VoiceSaved =
  | { kind: 'saved'; config: VoiceConfig; changed: string[] }
  | { kind: 'refused'; results: VoiceResult[] }
  | { kind: 'invalid' }

const PATH = '/system/config/voice'
// A save verifies against the real services first (a few seconds each).
const SLOW_MS = 30_000

const json = (body: unknown) => JSON.stringify(body)

/** The 422 has two shapes: `{ok: false, results}` (our rules and verification) and `{detail: [...]}` (the body is malformed). */
function results(body: unknown): VoiceResult[] | null {
  const r = (body as { results?: unknown } | null)?.results
  return Array.isArray(r) ? (r as VoiceResult[]) : null
}

export const getVoice = () => api<VoiceConfig>(PATH)

/** Checks a proposal against the real services; writes nothing. */
export async function verifyVoice(update: VoiceUpdate): Promise<VoiceOutcome> {
  const body = await api<unknown>(`${PATH}/verify`, { method: 'POST', body: json(update), timeoutMs: SLOW_MS, okStatuses: [422] })
  const parts = results(body)
  return parts ? { kind: 'results', ok: (body as { ok?: unknown }).ok === true, results: parts } : { kind: 'invalid' }
}

/** Saves what verifies, only if the file is still the one `etag` names (409 `config_changed`, 428 without it). */
export async function saveVoice(update: VoiceUpdate, etag: string): Promise<VoiceSaved> {
  const body = await api<unknown>(PATH, {
    method: 'PUT',
    body: json(update),
    headers: { 'If-Match': `"${etag}"` },
    timeoutMs: SLOW_MS,
    okStatuses: [422],
  })
  const refused = results(body)
  if (refused) return { kind: 'refused', results: refused }
  if (body && typeof body === 'object' && 'detail' in body) return { kind: 'invalid' }
  const { changed, ...config } = body as VoiceConfig & { changed?: string[] }
  return { kind: 'saved', config, changed: changed ?? [] }
}

/** 202: the gateway restarts about a second later, cutting every open session and dictation. */
export const restartGateway = () => api<{ restarting: true; supervisor: string }>('/system/restart', { method: 'POST' })
