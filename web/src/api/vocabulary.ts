import { api } from './http'

// The speech vocabulary (JGW 2026-12-15): src/fogar_gateway/api/vocabulary_routes.py. The words and
// rules are personal data: nothing here logs or stores one beyond the lists the view shows.

export type VocabularySource = 'manual' | 'learned'

export interface VocabularyTerm {
  id: number
  term: string
  source: VocabularySource
  hits: number
  created_at: string | null
  last_used_at: string | null
}

export interface VocabularyRule {
  id: number
  from: string
  to: string
  source: VocabularySource
  created_at: string | null
  last_used_at: string | null
}

/** Whose vocabulary: the calling person's own (`/me`) or a household's (owner or admin, `/homes/{id}`). */
export type VocabularyOwner = { kind: 'me' } | { kind: 'home'; id: string }

const base = (o: VocabularyOwner): string => (o.kind === 'me' ? '/me/vocabulary' : `/homes/${encodeURIComponent(o.id)}/vocabulary`)
const json = (body: unknown) => JSON.stringify(body)

export const listTerms = (o: VocabularyOwner) => api<VocabularyTerm[]>(base(o))
/** 201 new, 200 already there; 422 a text that does not fit, 409 `vocabulary_full`, 429 too many writes. */
export const addTerm = (o: VocabularyOwner, term: string) => api<VocabularyTerm>(base(o), { method: 'POST', body: json({ term }) })
export const deleteTerm = (o: VocabularyOwner, id: number) => api<void>(`${base(o)}/${id}`, { method: 'DELETE' })

export const listRules = (o: VocabularyOwner) => api<VocabularyRule[]>(`${base(o)}/replacements`)
/** As `addTerm`, plus 409 `rule_exists`: a rule with that `from` and another `to` is deleted first. */
export const addRule = (o: VocabularyOwner, from: string, to: string) =>
  api<VocabularyRule>(`${base(o)}/replacements`, { method: 'POST', body: json({ from, to }) })
export const deleteRule = (o: VocabularyOwner, id: number) => api<void>(`${base(o)}/replacements/${id}`, { method: 'DELETE' })
