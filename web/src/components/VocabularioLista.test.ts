import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { VocabularyOwner, VocabularyRule, VocabularyTerm } from '@/api/vocabulary'
import VocabularioLista from './VocabularioLista.vue'

vi.mock('@/api/vocabulary', () => ({
  listTerms: vi.fn(),
  listRules: vi.fn(),
  addTerm: vi.fn(),
  addRule: vi.fn(),
  deleteTerm: vi.fn(),
  deleteRule: vi.fn(),
}))
vi.mock('@/lib/toasts', () => ({ toast: vi.fn() }))
const api = vi.mocked(await import('@/api/vocabulary'))
const { toast } = vi.mocked(await import('@/lib/toasts'))

const term = (id: number, text: string, source: VocabularyTerm['source'] = 'manual'): VocabularyTerm => ({
  id,
  term: text,
  source,
  hits: 0,
  created_at: null,
  last_used_at: null,
})
const rule = (id: number, from: string, to: string, source: VocabularyRule['source'] = 'manual'): VocabularyRule => ({
  id,
  from,
  to,
  source,
  created_at: null,
  last_used_at: null,
})

const flush = async () => {
  for (let i = 0; i < 10; i++) await nextTick()
}
async function mount(owner: VocabularyOwner = { kind: 'me' }) {
  const el = document.createElement('div')
  createApp(VocabularioLista, { owner, titulo: 'Lo mío' }).use(createPinia()).mount(el)
  await flush()
  return el
}
const submit = async (form: Element) => {
  form.dispatchEvent(new Event('submit', { cancelable: true }))
  await flush()
}
const type = async (input: HTMLInputElement, value: string) => {
  input.value = value
  input.dispatchEvent(new Event('input'))
  await nextTick()
}
const forms = (el: HTMLElement) => [...el.querySelectorAll('form.alta')]
const inputs = (form: Element) => [...form.querySelectorAll('input')] as HTMLInputElement[]
const borrar = (el: HTMLElement, label: string) =>
  [...el.querySelectorAll('button')].find((b) => b.getAttribute('aria-label') === label) as HTMLButtonElement

beforeEach(() => {
  vi.clearAllMocks()
  api.listTerms.mockResolvedValue([term(1, 'Fogar'), term(2, 'Zq7Appendix', 'learned')])
  api.listRules.mockResolvedValue([rule(3, 'mina', 'main'), rule(4, 'oido', 'Hoyo', 'learned')])
})

describe('VocabularioLista', () => {
  it('lists the words and rules of the owner it was given, marking what was learned', async () => {
    const el = await mount({ kind: 'home', id: 'casa' })
    expect(api.listTerms).toHaveBeenCalledWith({ kind: 'home', id: 'casa' })
    expect(api.listRules).toHaveBeenCalledWith({ kind: 'home', id: 'casa' })
    const filas = [...el.querySelectorAll('.filas li')].map((li) => [...li.children].map((c) => c.textContent?.trim()).join(' '))
    expect(filas).toEqual([
      'Fogar Manual Borrar',
      'Zq7Appendix Aprendida Borrar',
      'mina → main Manual Borrar',
      'oido → Hoyo Aprendida Borrar',
    ])
  })

  it('says so when there is nothing yet, and when it cannot read', async () => {
    api.listTerms.mockResolvedValue([])
    api.listRules.mockResolvedValue([])
    expect((await mount()).textContent).toContain('Todavía no hay nada.')
    api.listTerms.mockRejectedValue(new ApiError('server', 500, 'x'))
    const el = await mount()
    expect(el.textContent).toContain('No pude leer este vocabulario.')
    expect(el.querySelector('form')).toBeNull()
  })

  it('tells a session that is not a person to sign in, instead of the generic error', async () => {
    const dicho = 'Esta sesión no es de una persona: entra con tu cuenta para ver tu vocabulario.'
    for (const code of ['person_required', 'missing_scope']) {
      api.listTerms.mockRejectedValue(new ApiError('forbidden', 403, code))
      const el = await mount()
      expect(el.textContent).toContain(dicho)
      expect(el.textContent).not.toContain('No pude leer')
      expect(el.querySelector('form')).toBeNull()
    }
    // The household's list keeps the generic text: it is not about a person.
    const casa = await mount({ kind: 'home', id: 'casa' })
    expect(casa.textContent).toContain('No pude leer este vocabulario.')
    expect(casa.textContent).not.toContain(dicho)
  })

  it('adds a word trimmed, clears the field and reloads', async () => {
    const el = await mount()
    const [alta] = forms(el)
    await type(inputs(alta!)[0]!, '  Garre  ')
    api.addTerm.mockResolvedValue(term(9, 'Garre'))
    await submit(alta!)
    expect(api.addTerm).toHaveBeenCalledWith({ kind: 'me' }, 'Garre')
    expect(inputs(alta!)[0]!.value).toBe('')
    expect(api.listTerms).toHaveBeenCalledTimes(2)
  })

  it('does not call the gateway for a word that cannot fit, and says why next to the field', async () => {
    const el = await mount()
    const [alta] = forms(el)
    await submit(alta!)
    expect(el.textContent).toContain('No puede estar vacío.')
    await type(inputs(alta!)[0]!, 'ñ'.repeat(21))
    await submit(alta!)
    expect(el.textContent).toContain('Máximo 40 bytes')
    await type(inputs(alta!)[0]!, 'a​b') // zero-width space (an input strips a newline by itself)
    await submit(alta!)
    expect(el.textContent).toContain('invisibles')
    expect(api.addTerm).not.toHaveBeenCalled()
  })

  it('shows the gateway’s refusals as a message, and an unknown failure as a toast', async () => {
    const el = await mount()
    const [alta] = forms(el)
    await type(inputs(alta!)[0]!, 'Garre')
    api.addTerm.mockRejectedValueOnce(new ApiError('conflict', 409, 'vocabulary_full'))
    await submit(alta!)
    expect(el.textContent).toContain('Has llegado al máximo')
    expect(toast).not.toHaveBeenCalled()
    api.addTerm.mockRejectedValueOnce(new ApiError('server', 500, 'boom'))
    await submit(alta!)
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido añadirla', 'Prueba otra vez.')
    expect(inputs(alta!)[0]!.value).toBe('Garre') // kept to try again
  })

  it('adds a rule with both texts, and refuses it if one does not fit', async () => {
    const el = await mount()
    const reglas = forms(el)[1]!
    const [oigo, escribe] = inputs(reglas) as [HTMLInputElement, HTMLInputElement]
    await type(oigo, 'a')
    await submit(reglas)
    expect(api.addRule).not.toHaveBeenCalled()
    expect(el.textContent).toContain('No puede estar vacío.')
    await type(escribe, 'b')
    api.addRule.mockResolvedValue(rule(8, 'a', 'b'))
    await submit(reglas)
    expect(api.addRule).toHaveBeenCalledWith({ kind: 'me' }, 'a', 'b')
    expect([oigo.value, escribe.value]).toEqual(['', ''])
  })

  it('tells that a rule with another destination exists', async () => {
    const el = await mount()
    const reglas = forms(el)[1]!
    const [oigo, escribe] = inputs(reglas) as [HTMLInputElement, HTMLInputElement]
    await type(oigo, 'mina')
    await type(escribe, 'otra')
    api.addRule.mockRejectedValueOnce(new ApiError('conflict', 409, 'rule_exists'))
    await submit(reglas)
    expect(el.textContent).toContain('otro destino')
  })

  it('deletes a word or a rule, learned or manual, and reloads', async () => {
    const el = await mount()
    api.deleteTerm.mockResolvedValue(undefined)
    borrar(el, 'Borrar la palabra Zq7Appendix').click()
    await flush()
    expect(api.deleteTerm).toHaveBeenCalledWith({ kind: 'me' }, 2)
    api.deleteRule.mockResolvedValue(undefined)
    borrar(el, 'Borrar la regla oido → Hoyo').click()
    await flush()
    expect(api.deleteRule).toHaveBeenCalledWith({ kind: 'me' }, 4)
    expect(api.listTerms).toHaveBeenCalledTimes(3)
  })

  it('a delete that finds it already gone just refreshes; any other failure says so', async () => {
    const el = await mount()
    api.deleteTerm.mockRejectedValueOnce(new ApiError('not-found', 404, 'Not found'))
    borrar(el, 'Borrar la palabra Fogar').click()
    await flush()
    expect(toast).not.toHaveBeenCalled()
    api.deleteTerm.mockRejectedValueOnce(new ApiError('server', 500, 'boom'))
    borrar(el, 'Borrar la palabra Fogar').click()
    await flush()
    expect(toast).toHaveBeenCalledWith('bad', 'No he podido borrarla', 'Sigue ahí. Prueba otra vez.')
  })
})
