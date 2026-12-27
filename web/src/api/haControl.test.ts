import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ACTIONS_PAGE, deletePolicy, errorCode, errorReason, getActions, getControls, getPolicies, postAction, putPolicy } from './haControl'

function reply(status: number, body: unknown) {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const fallo = async (p: Promise<unknown>) => p.then(() => null, (e: unknown) => e)

describe('control de la casa (#464)', () => {
  setActivePinia(createPinia())
  afterEach(() => vi.unstubAllGlobals())

  it('una orden va a su entidad, con parámetros y confirmación solo si los hay', async () => {
    const fetch = reply(200, { ok: true })
    await postAction('light.salon', { action: 'turn_on' })
    await postAction('light.salon', { action: 'turn_on', params: { brightness_pct: 40 } })
    await postAction('lock.entrada', { action: 'unlock', confirm: true })
    expect(fetch.mock.calls.map(([url, init]) => [url, init?.method, init?.body])).toEqual([
      ['/home/ha/entities/light.salon/actions', 'POST', '{"action":"turn_on"}'],
      ['/home/ha/entities/light.salon/actions', 'POST', '{"action":"turn_on","params":{"brightness_pct":40}}'],
      ['/home/ha/entities/lock.entrada/actions', 'POST', '{"action":"unlock","confirm":true}'],
    ])
  })

  it('lee los controles, los ajustes y el registro', async () => {
    let fetch = reply(200, { entities: { 'light.salon': [{ action: 'turn_on', level: 'everyday', decision: 'allow', reason: null }] } })
    expect(await getControls()).toEqual({ 'light.salon': [{ action: 'turn_on', level: 'everyday', decision: 'allow', reason: null }] })
    expect(fetch.mock.calls[0]![0]).toBe('/home/ha/controls')
    fetch = reply(200, { policies: [{ entity_id: 'lock.entrada', mode: 'blocked', known: true, updated_at: 'x', updated_by_actor: 'machine', updated_by: null }] })
    expect((await getPolicies()).policies[0]!.mode).toBe('blocked')
    expect(fetch.mock.calls[0]![0]).toBe('/home/ha/policies')
    fetch = reply(200, { actions: [] })
    expect(await getActions()).toEqual([])
    await getActions(41)
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      `/home/ha/actions?limit=${ACTIONS_PAGE}`,
      `/home/ha/actions?limit=${ACTIONS_PAGE}&before=41`,
    ])
  })

  it('pone y quita el ajuste de una entidad', async () => {
    const fetch = reply(200, { ok: true })
    await putPolicy('lock.entrada', 'all_delicate')
    await deletePolicy('lock.entrada')
    expect(fetch.mock.calls.map(([url, init]) => [url, init?.method, init?.body])).toEqual([
      ['/home/ha/policies/lock.entrada', 'PUT', '{"mode":"all_delicate"}'],
      ['/home/ha/policies/lock.entrada', 'DELETE', undefined],
    ])
  })

  it('un error {detail:{code}} llega con su código y su motivo', async () => {
    reply(403, { detail: { code: 'action_not_allowed', reason: 'delicate_requires_admin' } })
    let e = await fallo(postAction('lock.entrada', { action: 'unlock' }))
    expect(e).toMatchObject({ status: 403, message: 'action_not_allowed' })
    expect([errorCode(e), errorReason(e)]).toEqual(['action_not_allowed', 'delicate_requires_admin'])
    reply(503, { detail: { code: 'ha_unavailable', status: 'syncing' } })
    e = await fallo(getControls())
    expect([errorCode(e), errorReason(e)]).toEqual(['ha_unavailable', null])
    reply(409, { detail: { code: 'confirmation_required' } })
    expect(errorCode(await fallo(postAction('lock.entrada', { action: 'unlock' })))).toBe('confirmation_required')
  })

  it('missing_scope sigue con su formato; sin red, sin sesión o sin código tienen el suyo', async () => {
    reply(403, { detail: 'missing_scope' })
    expect(errorCode(await fallo(postAction('light.salon', { action: 'turn_on' })))).toBe('missing_scope')
    reply(401, { detail: 'not_authenticated' })
    expect(errorCode(await fallo(getControls()))).toBe('unauthorized')
    reply(500, {})
    expect(errorCode(await fallo(getControls()))).toBe('error')
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('x'))))
    expect(errorCode(await fallo(getControls()))).toBe('network')
    expect(errorCode(new Error('otra cosa'))).toBe('error')
  })
})
