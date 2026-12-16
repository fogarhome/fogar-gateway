import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { addRule, addTerm, deleteRule, deleteTerm, listRules, listTerms } from './vocabulary'

function reply(status: number, body: unknown) {
  const fetch = vi.fn(async (..._args: unknown[]) => new Response(status === 204 ? null : JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const sent = (fetch: ReturnType<typeof reply>) => fetch.mock.calls[0] as unknown as [string, RequestInit]

describe('vocabulary API', () => {
  setActivePinia(createPinia())
  afterEach(() => vi.unstubAllGlobals())

  it('the person’s own live under /me/vocabulary', async () => {
    const fetch = reply(200, [])
    await listTerms({ kind: 'me' })
    expect(sent(fetch)[0]).toBe('/me/vocabulary')
    await listRules({ kind: 'me' })
    expect(fetch.mock.calls[1]![0]).toBe('/me/vocabulary/replacements')
  })

  it('the household’s live under /homes/{id}/vocabulary, with the id escaped', async () => {
    const fetch = reply(200, [])
    await listTerms({ kind: 'home', id: 'a/b c' })
    expect(sent(fetch)[0]).toBe('/homes/a%2Fb%20c/vocabulary')
    await listRules({ kind: 'home', id: 'home' })
    expect(fetch.mock.calls[1]![0]).toBe('/homes/home/vocabulary/replacements')
  })

  it('adding sends the text as JSON; a rule uses `from` and `to`', async () => {
    const fetch = reply(201, { id: 1 })
    await addTerm({ kind: 'me' }, 'Fogar')
    const [url, init] = sent(fetch)
    expect([url, init.method, JSON.parse(init.body as string)]).toEqual(['/me/vocabulary', 'POST', { term: 'Fogar' }])
    await addRule({ kind: 'home', id: 'h' }, 'mina', 'main')
    const second = fetch.mock.calls[1] as unknown as [string, RequestInit]
    expect([second[0], JSON.parse(second[1].body as string)]).toEqual(['/homes/h/vocabulary/replacements', { from: 'mina', to: 'main' }])
  })

  it('deleting is a DELETE on the row id', async () => {
    const fetch = reply(204, null)
    await deleteTerm({ kind: 'me' }, 7)
    await deleteRule({ kind: 'me' }, 9)
    expect(fetch.mock.calls.map((c) => [(c as unknown[])[0], ((c as unknown[])[1] as RequestInit).method])).toEqual([
      ['/me/vocabulary/7', 'DELETE'],
      ['/me/vocabulary/replacements/9', 'DELETE'],
    ])
  })

  it('a stable error code reaches the caller as the message', async () => {
    reply(409, { detail: { code: 'vocabulary_full' } })
    await expect(addTerm({ kind: 'me' }, 'x')).rejects.toMatchObject({ status: 409, kind: 'conflict', message: 'vocabulary_full' })
  })
})
