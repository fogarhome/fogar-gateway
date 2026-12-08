import { api } from '@/api/http'

// La tarjeta de un enlace del chat: `GET /links/preview` (src/fogar_gateway/api/link_routes.py). Hoy
// solo PR e issues de repos públicos de GitHub. Sin tarjeta (204, error, sin sesión…) queda el
// enlace normal, sin aviso: es un adorno, el enlace funciona igual.

export type LinkState = 'open' | 'draft' | 'merged' | 'closed'
export interface LinkPreview {
  kind: 'pr' | 'issue'
  repo: string
  number: number
  title: string
  state: LinkState
}

// La misma forma que acepta el gateway (`services/link_preview.py`): lo demás ni se pregunta. Los
// casos de `githubLinks.json` los comprueban los dos lados.
const GITHUB =
  /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?!\.{1,2}\/)[A-Za-z0-9._-]{1,100}\/(?:pull|issues)\/[1-9][0-9]{0,8}(?:\/(?:files|commits|checks))?\/?(?:[?#]\S*)?$/

export const isGithubLink = (href: string) => href.length <= 2048 && GITHUB.test(href)

/** What a GitHub PR or issue link says by itself, with no request: enough for its badge. */
export interface GithubRef {
  owner: string
  repo: string
  kind: 'pr' | 'issue'
  number: number
}

/** The home organisation: its repos are shown without the owner (`fogar-gateway#527`). */
export const HOME_OWNER = 'fogarhome'

export function parseGithubLink(href: string): GithubRef | null {
  if (!isGithubLink(href)) return null
  const [, owner, repo, kind, number] = new URL(href).pathname.split('/')
  return { owner: owner!, repo: repo!, kind: kind === 'pull' ? 'pr' : 'issue', number: Number(number) }
}

/** `repo#n` for the home organisation, `owner/repo#n` for anyone else. */
export function refLabel(ref: GithubRef): string {
  const repo = ref.owner.toLowerCase() === HOME_OWNER ? ref.repo : `${ref.owner}/${ref.repo}`
  return `${repo}#${ref.number}`
}

const KINDS = new Set(['pr', 'issue'])
const STATES = new Set(['open', 'draft', 'merged', 'closed'])

function valid(p: unknown): p is LinkPreview {
  if (!p || typeof p !== 'object') return false
  const v = p as Record<string, unknown>
  return (
    KINDS.has(v.kind as string) &&
    STATES.has(v.state as string) &&
    typeof v.repo === 'string' &&
    typeof v.title === 'string' &&
    Number.isInteger(v.number)
  )
}

// Una consulta por URL mientras dure la página: pintar otra vez el mensaje no vuelve a preguntar.
const MAX_CACHED = 500
const cache = new Map<string, Promise<LinkPreview | null>>()

export function linkPreview(href: string): Promise<LinkPreview | null> {
  if (!isGithubLink(href)) return Promise.resolve(null)
  let p = cache.get(href)
  if (!p) {
    if (cache.size >= MAX_CACHED) cache.clear()
    p = api<unknown>(`/links/preview?url=${encodeURIComponent(href)}`)
      .then((body) => (valid(body) ? body : null))
      .catch(() => {
        cache.delete(href) // un corte o un 401: se vuelve a preguntar la próxima vez que se pinte
        return null
      })
    cache.set(href, p)
  }
  return p
}

/** Solo para los tests. */
export const clearLinkPreviews = () => cache.clear()
