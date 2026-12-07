import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import shared from '@/lib/githubLinks.json'
import { clearLinkPreviews, isGithubLink, linkPreview } from '@/lib/linkPreview'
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
  createApp({ render: () => h(MensajeConversacion, { quien: 'Fogar', propio: false, texto, escribiendo }) }).mount(el)
  for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r)) // la consulta y su render
  await nextTick()
  return el
}

beforeEach(() => {
  setActivePinia(createPinia())
  clearLinkPreviews()
})
afterEach(() => vi.unstubAllGlobals())

describe('TarjetaGithub', () => {
  it.each([
    ['open', 'Abierta'],
    ['draft', 'Borrador'],
    ['merged', 'Fusionada'],
    ['closed', 'Cerrada'],
  ] as const)('una PR %s sale como tarjeta con su estado en texto y en color', async (state, text) => {
    const fetch = reply(200, { kind: 'pr', repo: 'fogarhome/fogar-gateway', number: 516, title: 'UI del chat', state })
    const el = await mount(`Hecho: ${PR}`)
    expect(fetch.mock.calls[0]![0]).toBe(`/links/preview?url=${encodeURIComponent(PR)}`)
    const card = el.querySelector('a.tarjeta')!
    expect(card.classList.contains(state)).toBe(true)
    expect(card.getAttribute('href')).toBe(PR)
    expect(card.textContent).toContain('fogarhome/fogar-gateway#516')
    expect(card.querySelector('.titulo')?.textContent).toBe('UI del chat')
    expect(card.querySelector('.estado')?.textContent).toBe(text)
  })

  it.each([
    ['sin vista previa (204)', 204, undefined],
    ['error del gateway', 500, { detail: 'x' }],
    ['sin sesión', 401, { detail: 'not_authenticated' }],
    ['respuesta con otra forma', 200, { kind: 'pr', state: '<b>' }],
  ])('%s: queda el enlace normal, sin aviso', async (_, status, body) => {
    reply(status, body)
    const el = await mount(`Hecho: ${PR}`)
    expect(el.querySelector('.tarjeta')).toBeNull()
    expect(el.querySelector('a')?.getAttribute('href')).toBe(PR)
    expect(el.textContent).toBe(`FogarHecho: ${PR}`)
  })

  it('mientras Fogar escribe no pregunta: la URL puede estar a medias', async () => {
    const fetch = reply(204)
    const el = await mount(`Mira ${PR}`, true)
    expect(fetch).not.toHaveBeenCalled()
    expect(el.querySelector('a')?.getAttribute('href')).toBe(PR)
  })

  it('como mucho 10 tarjetas por mensaje: el resto, enlace normal sin preguntar', async () => {
    const fetch = reply(204)
    await mount(Array.from({ length: 15 }, (_, i) => `https://github.com/a/b/pull/${i + 1}`).join('\n'))
    expect(fetch).toHaveBeenCalledTimes(10)
  })

  it('otros enlaces nunca se preguntan', async () => {
    const fetch = reply(204)
    await mount('[x](https://example.com/a/b/pull/1) y https://github.com/fogarhome')
    expect(fetch).not.toHaveBeenCalled()
  })
})

describe('linkPreview', () => {
  it('una sola consulta por URL que contestó (también un 204)', async () => {
    const fetch = reply(204)
    await Promise.all([linkPreview(PR), linkPreview(PR)])
    await linkPreview(PR)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('un fallo de red o un 401 no se recuerda: se vuelve a preguntar', async () => {
    const fetch = reply(401, { detail: 'not_authenticated' })
    expect(await linkPreview(PR)).toBeNull()
    await linkPreview(PR)
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it.each(shared.accept)('acepta %s, como el gateway', (url) => expect(isGithubLink(url)).toBe(true))
  it.each(shared.reject)('rechaza %s, como el gateway', (url) => expect(isGithubLink(url)).toBe(false))
})
