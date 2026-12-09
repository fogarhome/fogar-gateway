import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import shared from '@/lib/githubLinks.json'
import { clearLinkPreviews, isGithubLink, linkPreview, parseGithubLink, refLabel } from '@/lib/linkPreview'
import MensajeConversacion from './MensajeConversacion.vue'

const PR = 'https://github.com/fogarhome/fogar-gateway/pull/516'

function reply(status: number, body?: unknown) {
  const fetch = vi.fn(async (_url: string) =>
    status === 204 ? new Response(null, { status }) : new Response(JSON.stringify(body), { status }),
  )
  vi.stubGlobal('fetch', fetch)
  return fetch
}

async function mount(texto: string, escribiendo = false) {
  const el = document.createElement('div')
  document.body.append(el)
  createApp({ render: () => h(MensajeConversacion, { quien: 'Fogar', propio: false, texto, escribiendo }) }).mount(el)
  for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r)) // the request and its render
  await nextTick()
  return el
}

beforeEach(() => {
  setActivePinia(createPinia())
  clearLinkPreviews()
})
afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

describe('GithubBadge', () => {
  it.each([
    ['open', 'Abierta'],
    ['draft', 'Borrador'],
    ['merged', 'Fusionada'],
    ['closed', 'Cerrada'],
  ] as const)('a %s PR: icon + repo#n, state as colour and as text', async (state, text) => {
    const fetch = reply(200, { kind: 'pr', repo: 'fogarhome/fogar-gateway', number: 516, title: 'UI del chat', state })
    const el = await mount(`Hecho: ${PR}`)
    expect(fetch.mock.calls[0]![0]).toBe(`/links/preview?url=${encodeURIComponent(PR)}`)
    const badge = el.querySelector('a.badge')!
    expect(badge.classList.contains(state)).toBe(true)
    expect(badge.getAttribute('href')).toBe(PR)
    expect(badge.textContent?.trim()).toBe('fogar-gateway#516') // home org: no owner
    expect(badge.getAttribute('aria-label')).toBe(`PR fogarhome/fogar-gateway#516, ${text}, UI del chat`)
    expect(el.textContent).not.toContain('github.com')
  })

  it.each([
    ['no preview (204)', 204, undefined],
    ['gateway error', 500, { detail: 'x' }],
    ['no session', 401, { detail: 'not_authenticated' }],
    ['another shape', 200, { kind: 'pr', state: '<b>' }],
  ])('%s: the badge stays, neutral, from the URL alone', async (_, status, body) => {
    reply(status, body)
    const el = await mount(`Hecho: ${PR}`)
    const badge = el.querySelector('a.badge')!
    expect(badge.classList.contains('unknown')).toBe(true)
    expect(badge.textContent?.trim()).toBe('fogar-gateway#516')
    expect(badge.getAttribute('aria-label')).toBe('PR fogarhome/fogar-gateway#516')
  })

  it('every link becomes a badge: no cap of 10', async () => {
    const fetch = reply(204)
    const el = await mount(Array.from({ length: 30 }, (_, i) => `- https://github.com/a/b/pull/${i + 1}`).join('\n'))
    expect(el.querySelectorAll('a.badge')).toHaveLength(30)
    expect(fetch).toHaveBeenCalledTimes(30) // jsdom has no IntersectionObserver: all load at once
    expect(el.querySelector('a.badge')!.textContent?.trim()).toBe('a/b#1') // another owner: shown
  })

  it('an issue gets its own icon and kind', async () => {
    reply(200, { kind: 'issue', repo: 'fogarhome/days', number: 4, title: 'Fallo', state: 'closed' })
    const el = await mount('Mira https://github.com/fogarhome/days/issues/4')
    expect(el.querySelector('a.badge')!.getAttribute('aria-label')).toBe('Issue fogarhome/days#4, Cerrada, Fallo')
  })

  it('keyboard focus shows the detail; Escape or a scroll hides it', async () => {
    reply(200, { kind: 'pr', repo: 'fogarhome/fogar-gateway', number: 516, title: 'UI del chat', state: 'open' })
    const el = await mount(`Hecho: ${PR}`)
    const badge = el.querySelector<HTMLAnchorElement>('a.badge')!
    badge.dispatchEvent(new FocusEvent('focus'))
    await nextTick()
    const tip = document.querySelector('.gh-tip')!
    expect(tip.textContent).toContain('UI del chat')
    expect(tip.textContent).toContain('Abierta')
    expect(tip.getAttribute('aria-hidden')).toBe('true') // the accessible name already says it
    badge.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(document.querySelector('.gh-tip')).toBeNull()
    badge.dispatchEvent(new FocusEvent('focus'))
    await nextTick()
    window.dispatchEvent(new Event('scroll'))
    await nextTick()
    expect(document.querySelector('.gh-tip')).toBeNull()
  })

  it('a link with its own words keeps them, badge after; "#522" alone is just the badge', async () => {
    reply(204)
    const el = await mount(`Mira [el arreglo del login](${PR}) y [#522](https://github.com/fogarhome/fogar-gateway/pull/522)`)
    const words = [...el.querySelectorAll('a:not(.badge)')].map((a) => a.textContent)
    expect(words).toEqual(['el arreglo del login'])
    expect([...el.querySelectorAll('a.badge')].map((b) => b.textContent?.trim())).toEqual([
      'fogar-gateway#516',
      'fogar-gateway#522',
    ])
    expect(el.textContent).not.toContain('#522fogar') // the bare number is not repeated
  })

  it('while Fogar writes, no badges: the URL may be cut', async () => {
    const fetch = reply(204)
    const el = await mount(`Mira ${PR}`, true)
    expect(fetch).not.toHaveBeenCalled()
    expect(el.querySelector('a.badge')).toBeNull()
    expect(el.querySelector('a')?.getAttribute('href')).toBe(PR)
  })

  it('other links are never asked about and keep their host', async () => {
    const fetch = reply(204)
    const el = await mount('[x](https://example.com/a/b/pull/1) y https://github.com/fogarhome')
    expect(fetch).not.toHaveBeenCalled()
    expect(el.textContent).toContain('(example.com)')
  })
})

describe('linkPreview', () => {
  it('one request per URL that answered (a 204 too)', async () => {
    const fetch = reply(204)
    await Promise.all([linkPreview(PR), linkPreview(PR)])
    await linkPreview(PR)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('a network error or a 401 is not remembered: asked again', async () => {
    const fetch = reply(401, { detail: 'not_authenticated' })
    expect(await linkPreview(PR)).toBeNull()
    await linkPreview(PR)
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('reads repo, kind and number from the URL alone', () => {
    expect(parseGithubLink('https://github.com/fogarhome/fogar-gateway/pull/527/files')).toEqual({
      owner: 'fogarhome', repo: 'fogar-gateway', kind: 'pr', number: 527,
    })
    expect(refLabel(parseGithubLink('https://github.com/FogarHome/days/issues/4')!)).toBe('days#4')
    expect(parseGithubLink('https://example.com/a/b/pull/1')).toBeNull()
  })

  it.each(shared.accept)('accepts %s, like the gateway', (url) => expect(isGithubLink(url)).toBe(true))
  it.each(shared.reject)('rejects %s, like the gateway', (url) => expect(isGithubLink(url)).toBe(false))
})
