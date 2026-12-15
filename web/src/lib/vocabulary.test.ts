import { describe, expect, it } from 'vitest'
import { ApiError } from '@/api/http'
import { readProblem, RULE_MAX_BYTES, TERM_MAX_BYTES, textProblem, writeProblem } from './vocabulary'

describe('textProblem', () => {
  it('accepts a trimmed word and counts bytes, not letters', () => {
    expect(textProblem('  Fogar  ', TERM_MAX_BYTES)).toBeNull()
    expect(textProblem('ñ'.repeat(20), TERM_MAX_BYTES)).toBeNull() // 40 bytes
    expect(textProblem('ñ'.repeat(21), TERM_MAX_BYTES)).toContain('Máximo 40 bytes')
    expect(textProblem('a'.repeat(60), RULE_MAX_BYTES)).toBeNull()
    expect(textProblem('a'.repeat(61), RULE_MAX_BYTES)).toContain('Máximo 60 bytes')
  })

  it('refuses the empty, and the control or invisible characters', () => {
    expect(textProblem('   ', TERM_MAX_BYTES)).toBe('No puede estar vacío.')
    for (const bad of ['a\nb', 'a\u0000b', 'a​b', 'a‮b', 'a b'])
      expect(textProblem(bad, TERM_MAX_BYTES), JSON.stringify(bad)).toContain('invisibles')
  })

  it('normalizes to NFC before counting, like the gateway', () => {
    expect(textProblem('café'.repeat(8), TERM_MAX_BYTES)).toBeNull() // 8 × 5 bytes once composed
  })
})

describe('readProblem', () => {
  it('says a session that is not a person has no vocabulary of its own', () => {
    const dicho = 'Esta sesión no es de una persona: entra con tu cuenta para ver tu vocabulario.'
    expect(readProblem(new ApiError('forbidden', 403, 'person_required', { code: 'person_required' }))).toBe(dicho)
    expect(readProblem(new ApiError('forbidden', 403, 'missing_scope'))).toBe(dicho)
  })

  it('is null for any other failure', () => {
    expect(readProblem(new ApiError('forbidden', 403, 'other'))).toBeNull()
    expect(readProblem(new ApiError('server', 500, 'person_required'))).toBeNull()
    expect(readProblem(new ApiError('network', 0, 'x'))).toBeNull()
    expect(readProblem(new Error('x'))).toBeNull()
  })
})

describe('writeProblem', () => {
  it('says what the gateway said, in Spanish', () => {
    expect(writeProblem(new ApiError('invalid', 422, 'x'))).toContain('no acepta')
    expect(writeProblem(new ApiError('conflict', 409, 'vocabulary_full'))).toContain('máximo')
    expect(writeProblem(new ApiError('conflict', 409, 'rule_exists'))).toContain('otro destino')
    expect(writeProblem(new ApiError('too-many', 429, 'too_many_writes'))).toContain('Espera')
  })

  it('is null for what it does not know', () => {
    expect(writeProblem(new ApiError('server', 500, 'boom'))).toBeNull()
    expect(writeProblem(new Error('x'))).toBeNull()
  })
})
