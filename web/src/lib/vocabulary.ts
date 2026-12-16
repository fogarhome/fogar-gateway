import { ApiError } from '@/api/http'

// The transcriber's own limits (gateway: services/vocabulary.py): a term 1–40 bytes, a rule's
// `from`/`to` 1–60 bytes, trimmed, no control or invisible characters. The gateway is the one that
// decides; this only saves a round trip and says why in Spanish.
export const TERM_MAX_BYTES = 40
export const RULE_MAX_BYTES = 60

const bytes = (text: string): number => new TextEncoder().encode(text).length
// Control, format (zero-width, bidi marks), line/paragraph separators, surrogates, private use, unassigned.
const FORBIDDEN = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}\p{Co}\p{Cn}]/u

/** The Spanish reason a text does not fit, or `null` if it does. */
export function textProblem(raw: string, maxBytes: number): string | null {
  const text = raw.normalize('NFC').trim()
  if (!text) return 'No puede estar vacío.'
  if (bytes(text) > maxBytes) return `Máximo ${maxBytes} bytes (las letras con acento pesan 2).`
  if (FORBIDDEN.test(text)) return 'Sin saltos de línea ni caracteres invisibles.'
  return null
}

/** What a failed read of the person's own lists says; `null` when it is not one we know (the caller shows its generic text).
 * 403 `person_required` is a session that is not a person (the admin token, a household device) and `missing_scope`
 * one whose credential cannot read conversations: either way there is no personal vocabulary to show. */
export function readProblem(e: unknown): string | null {
  if (e instanceof ApiError && e.kind === 'forbidden' && (e.message === 'person_required' || e.message === 'missing_scope'))
    return 'Esta sesión no es de una persona: entra con tu cuenta para ver tu vocabulario.'
  return null
}

/** What a failed write says to the person; `null` when it is not one we know (the caller shows a toast). */
export function writeProblem(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null
  if (e.kind === 'invalid') return 'El gateway no acepta ese texto.'
  if (e.message === 'vocabulary_full') return 'Has llegado al máximo (200) y todo es manual: borra alguna para hacer sitio.'
  if (e.message === 'rule_exists') return 'Ya hay una regla con ese «Lo que oigo» y otro destino: borra esa primero.'
  if (e.kind === 'too-many') return 'Demasiados cambios seguidos. Espera un minuto.'
  return null
}
