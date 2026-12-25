import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ApiError } from '@/api/http'
import type { VoiceConfig } from '@/api/voice'
import { toasts } from '@/lib/toasts'
import { type Role, useSessionStore } from '@/stores/session'

vi.mock('@/api/voice', () => ({ getVoice: vi.fn(), verifyVoice: vi.fn(), saveVoice: vi.fn(), restartGateway: vi.fn() }))
vi.mock('@/lib/voz', async (original) => ({
  ...(await original<typeof import('@/lib/voz')>()),
  secureTransport: vi.fn(() => true),
  waitForRestart: vi.fn(),
}))
const api = await import('@/api/voice')
const voz = await import('@/lib/voz')
const getVoice = vi.mocked(api.getVoice)
const verifyVoice = vi.mocked(api.verifyVoice)
const saveVoice = vi.mocked(api.saveVoice)
const restartGateway = vi.mocked(api.restartGateway)
const secureTransport = vi.mocked(voz.secureTransport)
const waitForRestart = vi.mocked(voz.waitForRestart)
import VozView from './VozView.vue'

const SECRETO = 'S3CR3T-do-not-render'
const config = (p: Partial<VoiceConfig> = {}): VoiceConfig => ({
  stt: { provider: 'fogar', url: '127.0.0.1:8003', token_set: true, partials: true },
  tts: { provider: 'fogar', url: '127.0.0.1:8005', token_set: false },
  stt_fallback: 'off',
  stt_endpointing_ms: 1000,
  elevenlabs: { api_key_set: false, tts_voice: 'voz-1' },
  pending_restart: false,
  etag: 'e1',
  ...p,
})
const saved = (p: Partial<VoiceConfig> = {}) => ({ kind: 'saved' as const, config: config({ etag: 'e2', pending_restart: true, ...p }), changed: ['X'] })

const apps: { unmount: () => void }[] = []
// One screen at a time: useId() ids repeat across apps, so a second mount needs the first gone.
function teardown() {
  apps.splice(0).forEach((a) => a.unmount())
  document.body.innerHTML = ''
}
async function mount(role: Role = 'owner') {
  const pinia = createPinia()
  const el = document.createElement('div')
  document.body.appendChild(el)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: VozView }, { path: '/ajustes', component: { template: '<p />' } }, { path: '/conectar', component: { template: '<p />' } }],
  })
  await router.push('/')
  const app = createApp(VozView).use(pinia).use(router)
  const session = useSessionStore(pinia)
  session.signIn('tok', 'dev', { id: 'u', username: 'u', display_name: 'U', role }, false, ['settings'])
  app.mount(el)
  apps.push(app)
  await tick()
  return { el, app, session, router }
}
const unauthorized = () => new ApiError('unauthorized', 401, 'unauthorized')
const tick = async () => {
  for (let i = 0; i < 10; i++) await nextTick()
}
const q = <T extends Element = HTMLElement>(el: Element, id: string) => el.querySelector<T>(`[data-testid="${id}"]`)
const texto = (el: Element, id: string) => q(el, id)?.textContent?.replace(/\s+/g, ' ').trim()
const click = async (e: Element | null | undefined) => {
  ;(e as HTMLElement).click()
  await tick()
}
function input(root: Element, etiqueta: string): HTMLInputElement {
  const label = [...root.querySelectorAll('label')].find((l) => l.textContent?.trim() === etiqueta)
  return document.getElementById(label!.htmlFor) as HTMLInputElement
}
async function escribir(i: HTMLInputElement, valor: string) {
  i.value = valor
  i.dispatchEvent(new Event('input'))
  await tick()
}
async function elegir(sel: HTMLSelectElement, valor: string) {
  sel.value = valor
  sel.dispatchEvent(new Event('change'))
  await tick()
}
const boton = (el: Element, id: string) => q<HTMLButtonElement>(el, id)!
const cambiar = (el: Element, seccion: string) => [...q(el, seccion)!.querySelectorAll('button')].find((b) => b.textContent === 'Cambiar')!

beforeEach(() => {
  teardown()
  toasts.splice(0)
  vi.clearAllMocks()
  secureTransport.mockReturnValue(true)
  getVoice.mockResolvedValue(config())
})

describe('VozView: loading and secrets', () => {
  it('shows what is saved, and only whether each key is set', async () => {
    const { el } = await mount()
    expect(texto(el, 'stt-clave')).toBe('Clave: guardadaCambiar')
    expect(texto(el, 'tts-clave')).toBe('Clave: vacíaCambiar')
    expect(texto(el, 'el-clave')).toBe('Clave de API: vacíaCambiar')
    expect(input(q(el, 'seccion-stt')!, 'Dirección').value).toBe('127.0.0.1:8003')
    expect(el.querySelectorAll('input[type="password"]')).toHaveLength(0) // closed: no field, no value
  })

  it('«Cambiar» opens an empty password field with autocomplete off; the typed key is never rendered', async () => {
    const { el } = await mount()
    await click(cambiar(el, 'seccion-stt'))
    const campo = input(q(el, 'seccion-stt')!, 'Clave nueva')
    expect(campo.type).toBe('password')
    expect(campo.autocomplete).toBe('new-password')
    expect(campo.value).toBe('')
    await escribir(campo, SECRETO)
    expect(el.innerHTML).not.toContain(SECRETO)
    expect(el.textContent).not.toContain(SECRETO)
  })

  it('a load failure says why and offers «Reintentar»', async () => {
    getVoice.mockRejectedValueOnce(new ApiError('forbidden', 403, 'missing_scope'))
    const { el } = await mount()
    expect(texto(el, 'error-carga')).toBe('Este aparato no tiene permiso para cambiar la voz.')
    getVoice.mockResolvedValue(config())
    await click([...el.querySelectorAll('button')].find((b) => b.textContent === 'Reintentar'))
    expect(q(el, 'seccion-stt')).not.toBeNull()
  })
})

describe('VozView: verify and save', () => {
  it('«Comprobar» sends only the change and lists each part in Spanish; nothing is saved', async () => {
    verifyVoice.mockResolvedValue({
      kind: 'results',
      ok: false,
      results: [
        { part: 'stt', ok: true, reason: 'ok', detail: 'El transcriptor responde.' },
        { part: 'elevenlabs', ok: false, reason: 'rejected', detail: 'ElevenLabs rechazó la clave.' },
      ],
    })
    const { el } = await mount()
    expect(boton(el, 'comprobar').disabled).toBe(true) // nothing to check yet
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '0')
    await click(boton(el, 'comprobar'))
    expect(verifyVoice).toHaveBeenCalledWith({ stt_endpointing_ms: 0 })
    expect(saveVoice).not.toHaveBeenCalled()
    const r = texto(el, 'resultados')!
    expect(r).toContain('Algo no ha pasado la comprobación.')
    expect(r).toContain('Transcripción: El transcriptor responde.')
    expect(r).toContain('ElevenLabs: ElevenLabs rechazó la clave.')
  })

  it('«Guardar» sends If-Match with the etag from the GET, the typed key once, then forgets it', async () => {
    saveVoice.mockResolvedValue(saved())
    const { el } = await mount()
    await click(cambiar(el, 'seccion-stt'))
    await escribir(input(q(el, 'seccion-stt')!, 'Clave nueva'), SECRETO)
    await click(boton(el, 'guardar'))
    expect(saveVoice).toHaveBeenCalledWith({ stt: { provider: 'fogar', token: SECRETO } }, 'e1')
    expect(el.innerHTML).not.toContain(SECRETO)
    expect(el.querySelectorAll('input[type="password"]')).toHaveLength(0)
    expect(toasts[0]?.title).toBe('Cambios guardados')
    // The new etag is the next If-Match.
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    saveVoice.mockResolvedValue(saved())
    await click(boton(el, 'guardar'))
    expect(saveVoice).toHaveBeenLastCalledWith({ stt_endpointing_ms: 500 }, 'e2')
  })

  it('a failed save also forgets the key', async () => {
    saveVoice.mockResolvedValue({ kind: 'refused', results: [{ part: 'stt', ok: false, reason: 'rejected', detail: 'El transcriptor rechazó la clave.' }] })
    const { el } = await mount()
    await click(cambiar(el, 'seccion-stt'))
    await escribir(input(q(el, 'seccion-stt')!, 'Clave nueva'), SECRETO)
    await click(boton(el, 'guardar'))
    expect(texto(el, 'resultados')).toContain('No se ha guardado nada')
    expect(texto(el, 'resultados')).toContain('Transcripción: El transcriptor rechazó la clave.')
    expect(el.querySelectorAll('input[type="password"]')).toHaveLength(0)
    await click(cambiar(el, 'seccion-stt'))
    expect(input(q(el, 'seccion-stt')!, 'Clave nueva').value).toBe('')
    expect(toasts).toHaveLength(0)
  })

  it('422 with the framework shape says a value is not valid', async () => {
    saveVoice.mockResolvedValue({ kind: 'invalid' })
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(el, 'guardar'))
    expect(texto(el, 'error')).toBe('Algún valor no es válido. Revisa los campos.')
  })

  it('409 config_changed reloads the config, keeps the non-secret edits on top and drops the keys', async () => {
    saveVoice.mockRejectedValueOnce(new ApiError('conflict', 409, 'config_changed', { code: 'config_changed' }))
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await escribir(input(q(el, 'seccion-elevenlabs')!, 'Voz por defecto'), 'voz-2')
    await click(cambiar(el, 'seccion-stt'))
    await escribir(input(q(el, 'seccion-stt')!, 'Clave nueva'), SECRETO)
    // Meanwhile someone else changed the address and the pause.
    getVoice.mockResolvedValue(config({ stt: { provider: 'fogar', url: '10.0.0.9:8003', token_set: true, partials: true }, stt_endpointing_ms: 2000, etag: 'e9' }))
    await click(boton(el, 'guardar'))
    expect(getVoice).toHaveBeenCalledTimes(2)
    expect(texto(el, 'error')).toBe('Alguien cambió la configuración mientras editabas: la he recargado y he mantenido tus cambios; revísalos y guarda otra vez.')
    expect(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)').value).toBe('500') // mine over theirs
    expect(input(q(el, 'seccion-stt')!, 'Dirección').value).toBe('10.0.0.9:8003') // theirs, which I did not touch
    expect(input(q(el, 'seccion-elevenlabs')!, 'Voz por defecto').value).toBe('voz-2')
    expect(el.querySelectorAll('input[type="password"]')).toHaveLength(0)
    expect(el.innerHTML).not.toContain(SECRETO)
    // Saving again sends only my edits, against the new etag.
    saveVoice.mockResolvedValue(saved())
    await click(boton(el, 'guardar'))
    expect(saveVoice).toHaveBeenLastCalledWith({ stt_endpointing_ms: 500, elevenlabs: { tts_voice: 'voz-2' } }, 'e9')
  })

  it('a pasted key is sent trimmed', async () => {
    saveVoice.mockResolvedValue(saved())
    const { el } = await mount()
    await click(cambiar(el, 'seccion-stt'))
    await escribir(input(q(el, 'seccion-stt')!, 'Clave nueva'), `  ${SECRETO}\n`)
    await click(boton(el, 'guardar'))
    expect(saveVoice).toHaveBeenCalledWith({ stt: { provider: 'fogar', token: SECRETO } }, 'e1')
  })

  it('the fieldsets are disabled while saving or verifying, and open again after', async () => {
    let terminar: (v: Awaited<ReturnType<typeof saveVoice>>) => void = () => {}
    saveVoice.mockReturnValue(new Promise((r) => (terminar = r)))
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(el, 'guardar'))
    for (const s of ['seccion-stt', 'seccion-tts', 'seccion-elevenlabs']) expect(q<HTMLFieldSetElement>(el, s)!.disabled).toBe(true)
    expect(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)').matches(':disabled')).toBe(true)
    terminar(saved())
    await tick()
    for (const s of ['seccion-stt', 'seccion-tts', 'seccion-elevenlabs']) expect(q<HTMLFieldSetElement>(el, s)!.disabled).toBe(false)
  })

  it('with the transcription off the pause is ignored: an invalid one blocks nothing', async () => {
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '50')
    expect(boton(el, 'guardar').disabled).toBe(true)
    await elegir(q(el, 'seccion-stt')!.querySelector('select')!, 'off')
    expect(q(el, 'endpointing')).toBeNull()
    verifyVoice.mockResolvedValue({ kind: 'results', ok: true, results: [] })
    await click(boton(el, 'comprobar'))
    expect(verifyVoice).toHaveBeenCalledWith({ stt: { provider: 'off' } })
  })

  it('403 owner_required and 429 have their own sentences, never the server text', async () => {
    saveVoice.mockRejectedValueOnce(new ApiError('forbidden', 403, 'owner_required'))
    const { el } = await mount('admin')
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(el, 'guardar'))
    expect(texto(el, 'error')).toBe('Solo el dueño puede cambiar el servicio o la dirección.')
    saveVoice.mockRejectedValueOnce(new ApiError('too-many', 429, 'rate_limited', { code: 'rate_limited', secreto: 'x' }))
    await click(boton(el, 'guardar'))
    expect(texto(el, 'error')).toContain('Espera unos 5 segundos') // not the restart sentence
    verifyVoice.mockRejectedValueOnce(new ApiError('forbidden', 403, 'insecure_transport'))
    await click(boton(el, 'comprobar'))
    expect(texto(el, 'error')).toContain('entra por HTTPS (fogar-gw access setup)')
  })

  it('an invalid pause blocks both buttons', async () => {
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '50')
    expect(texto(el, 'endpointing')).toContain('0 (apagado) o de 200 a 10000')
    expect(boton(el, 'comprobar').disabled).toBe(true)
    expect(boton(el, 'guardar').disabled).toBe(true)
  })

  it('the fallback shows only with the Fogar transcriber, and warns about sending audio out and the bill', async () => {
    const { el } = await mount()
    expect(texto(el, 'reserva-aviso')).toContain('el audio sale de casa')
    expect(texto(el, 'reserva-aviso')).toContain('lo factura')
    await elegir(q<HTMLSelectElement>(el, 'seccion-stt')!.querySelector('select')!, 'elevenlabs')
    expect(q(el, 'reserva')).toBeNull()
    expect(q(el, 'stt-url')).toBeNull()
  })

  it('says the audio leaves home and is billed also when ElevenLabs is the transcription or the voice', async () => {
    const { el } = await mount()
    expect(q(el, 'elevenlabs-stt-aviso')).toBeNull()
    expect(q(el, 'elevenlabs-tts-aviso')).toBeNull()
    await elegir(q(el, 'seccion-stt')!.querySelector('select')!, 'elevenlabs')
    expect(texto(el, 'elevenlabs-stt-aviso')).toContain('el audio sale de casa')
    expect(texto(el, 'elevenlabs-stt-aviso')).toContain('lo factura')
    await elegir(q(el, 'seccion-tts')!.querySelector('select')!, 'elevenlabs')
    expect(texto(el, 'elevenlabs-tts-aviso')).toContain('sale de casa')
    expect(texto(el, 'elevenlabs-tts-aviso')).toContain('lo factura')
  })

  it('«Subtítulos en vivo» shows saved state and its one-line help, only with the Fogar transcriber', async () => {
    const { el } = await mount()
    expect(q<HTMLInputElement>(el, 'partials')!.checked).toBe(true)
    expect(texto(el, 'partials-ayuda')).toBe('Muestra el texto mientras hablas. Apagado: el texto llega al hacer una pausa.')
    expect(texto(el, 'seccion-stt')).toContain('Subtítulos en vivo')
    await elegir(q<HTMLSelectElement>(el, 'seccion-stt')!.querySelector('select')!, 'elevenlabs')
    expect(q(el, 'partials')).toBeNull()
    await elegir(q<HTMLSelectElement>(el, 'seccion-stt')!.querySelector('select')!, 'off')
    expect(q(el, 'partials')).toBeNull()
  })

  it('an admin can turn the live captions off: only that is sent, and no owner note blocks it', async () => {
    saveVoice.mockResolvedValue(saved({ stt: { provider: 'fogar', url: '127.0.0.1:8003', token_set: true, partials: false } }))
    const { el } = await mount('admin')
    const caja = q<HTMLInputElement>(el, 'partials')!
    expect(caja.disabled).toBe(false) // unlike the fallback, which is the owner's
    expect(boton(el, 'reserva').disabled).toBe(true)
    await click(caja)
    await click(boton(el, 'guardar'))
    expect(saveVoice).toHaveBeenCalledWith({ transcriber_partials: false }, 'e1')
    expect(q<HTMLInputElement>(el, 'partials')!.checked).toBe(false)
  })

  it('a refused live-captions part is named in Spanish', async () => {
    saveVoice.mockResolvedValue({ kind: 'refused', results: [{ part: 'transcriber_partials', ok: false, reason: 'invalid', detail: '' }] })
    const { el } = await mount()
    await click(q(el, 'partials'))
    await click(boton(el, 'guardar'))
    expect(texto(el, 'resultados')).toContain('Subtítulos en vivo: El valor no es válido.')
  })
})

describe('VozView: accessibility', () => {
  it('«Cambiar» names the key it changes', async () => {
    const { el } = await mount()
    expect(cambiar(el, 'seccion-stt').getAttribute('aria-label')).toBe('Cambiar Clave')
    expect(cambiar(el, 'seccion-elevenlabs').getAttribute('aria-label')).toBe('Cambiar Clave de API')
  })

  it('the owner-gated controls point at the owner note, and only when it is shown', async () => {
    const admin = await mount('admin')
    const nota = q(admin.el, 'nota-dueno')!
    const gated = [
      q(admin.el, 'seccion-stt')!.querySelector('select')!,
      input(q(admin.el, 'seccion-stt')!, 'Dirección'),
      boton(admin.el, 'reserva'),
      q(admin.el, 'seccion-tts')!.querySelector('select')!,
      input(q(admin.el, 'seccion-tts')!, 'Dirección'),
    ]
    for (const c of gated) expect(c.getAttribute('aria-describedby')?.split(' ')).toContain(nota.id)
    teardown()
    const owner = await mount('owner')
    expect(q(owner.el, 'seccion-stt')!.querySelector('select')!.hasAttribute('aria-describedby')).toBe(false)
  })
})

describe('VozView: owner and admin', () => {
  it('the owner edits provider, address and fallback', async () => {
    const { el } = await mount('owner')
    expect(q(el, 'nota-dueno')).toBeNull()
    expect(q<HTMLSelectElement>(el, 'seccion-stt')!.querySelector('select')!.disabled).toBe(false)
    expect(input(q(el, 'seccion-stt')!, 'Dirección').disabled).toBe(false)
    expect(boton(el, 'reserva').disabled).toBe(false)
  })

  it('an admin sees them disabled with the note, but still changes keys, the pause and the voice', async () => {
    saveVoice.mockResolvedValue(saved())
    const { el } = await mount('admin')
    expect(texto(el, 'nota-dueno')).toBe('Solo el dueño puede cambiar el servicio o la dirección.')
    for (const s of ['seccion-stt', 'seccion-tts']) {
      expect(q(el, s)!.querySelector('select')!.disabled).toBe(true)
      expect(input(q(el, s)!, 'Dirección').disabled).toBe(true)
    }
    expect(boton(el, 'reserva').disabled).toBe(true)
    expect(cambiar(el, 'seccion-stt').disabled).toBe(false)
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '800')
    await escribir(input(q(el, 'seccion-elevenlabs')!, 'Voz por defecto'), 'voz-2')
    await click(boton(el, 'guardar'))
    expect(saveVoice).toHaveBeenCalledWith({ stt_endpointing_ms: 800, elevenlabs: { tts_voice: 'voz-2' } }, 'e1')
  })
})

describe('VozView: transport', () => {
  it('over plain http outside this machine and the tailnet the key fields are disabled and say how to fix it', async () => {
    secureTransport.mockReturnValue(false)
    const { el } = await mount()
    expect(texto(el, 'nota-https')).toBe('Para cambiar claves, entra por HTTPS (fogar-gw access setup) o entra por la dirección *.ts.net del tailnet.')
    for (const s of ['seccion-stt', 'seccion-tts', 'seccion-elevenlabs']) expect(cambiar(el, s).disabled).toBe(true)
    // What is not a secret still works.
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    expect(boton(el, 'guardar').disabled).toBe(false)
  })

  it('no secret is sent when the transport check fails, even if one is in the form', async () => {
    secureTransport.mockReturnValue(false)
    verifyVoice.mockResolvedValue({ kind: 'results', ok: true, results: [] })
    saveVoice.mockResolvedValue(saved())
    const { el, app } = await mount()
    const state = (app as unknown as { _instance: { setupState: { form: Record<string, string> } } })._instance.setupState
    state.form.sttToken = SECRETO
    state.form.ttsToken = SECRETO
    state.form.elevenlabsKey = SECRETO
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(el, 'comprobar'))
    await click(boton(el, 'guardar'))
    expect(verifyVoice).toHaveBeenCalledWith({ stt_endpointing_ms: 500 })
    expect(saveVoice).toHaveBeenCalledWith({ stt_endpointing_ms: 500 }, 'e1')
    expect(JSON.stringify([verifyVoice.mock.calls, saveVoice.mock.calls])).not.toContain(SECRETO)
  })

  it('leaving the view empties the typed keys', async () => {
    const { el, app } = await mount()
    const state = (app as unknown as { _instance: { setupState: { form: Record<string, string> } } })._instance.setupState
    await click(cambiar(el, 'seccion-stt'))
    await escribir(input(q(el, 'seccion-stt')!, 'Clave nueva'), SECRETO)
    await click(cambiar(el, 'seccion-elevenlabs'))
    await escribir(input(q(el, 'seccion-elevenlabs')!, 'Clave de API nueva'), SECRETO)
    expect(state.form.sttToken).toBe(SECRETO)
    app.unmount()
    apps.splice(0)
    expect([state.form.sttToken, state.form.ttsToken, state.form.elevenlabsKey]).toEqual(['', '', ''])
  })
})

describe('VozView: turning a service off', () => {
  it('asks first; Cancel (or Escape) saves nothing, accepting does', async () => {
    saveVoice.mockResolvedValue(saved())
    const { el } = await mount()
    await elegir(q(el, 'seccion-stt')!.querySelector('select')!, 'off')
    await click(boton(el, 'guardar'))
    const dialogo = el.querySelector('[role="alertdialog"]')!
    expect(dialogo.textContent).toContain('Sin transcripción, los aparatos no podrán hablarle a Fogar')
    expect(dialogo.textContent).not.toMatch(/STT|TTS/)
    expect(saveVoice).not.toHaveBeenCalled()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await tick()
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(saveVoice).not.toHaveBeenCalled()

    await click(boton(el, 'guardar'))
    await click(q(el, 'aceptar'))
    expect(saveVoice).toHaveBeenCalledWith({ stt: { provider: 'off' } }, 'e1')
  })

  it('turning off a service that was already off does not ask', async () => {
    getVoice.mockResolvedValue(config({ tts: { provider: 'off', url: '', token_set: false } }))
    saveVoice.mockResolvedValue(saved())
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(el, 'guardar'))
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(saveVoice).toHaveBeenCalledOnce()
  })
})

describe('VozView: restart', () => {
  it('no button without pending_restart', async () => {
    const { el } = await mount()
    expect(q(el, 'reinicio')).toBeNull()
    expect(q(el, 'reiniciar')).toBeNull()
  })

  it('after saving, the banner offers «Reiniciar ahora»; nothing restarts before confirming', async () => {
    saveVoice.mockResolvedValue(saved())
    const { el } = await mount()
    await escribir(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(el, 'guardar'))
    expect(texto(el, 'reinicio')).toContain('Cambios guardados: se aplican al reiniciar.')

    await click(q(el, 'reiniciar'))
    expect(el.querySelector('[role="alertdialog"]')!.textContent).toContain('Se cortarán las conversaciones y la voz abiertas unos segundos.')
    expect(restartGateway).not.toHaveBeenCalled()
    await click([...el.querySelectorAll('button')].find((b) => b.textContent === 'Cancelar'))
    expect(restartGateway).not.toHaveBeenCalled()
    expect(q(el, 'reiniciar')).not.toBeNull()
  })

  it('confirming restarts, waits for the gateway to come back and reloads the config', async () => {
    getVoice.mockResolvedValue(config({ pending_restart: true }))
    restartGateway.mockResolvedValue({ restarting: true, supervisor: 'systemd' })
    waitForRestart.mockResolvedValue(config({ stt_endpointing_ms: 777 }))
    const { el } = await mount()
    await click(q(el, 'reiniciar'))
    await click(q(el, 'aceptar'))
    expect(restartGateway).toHaveBeenCalledOnce()
    expect(waitForRestart).toHaveBeenCalledOnce()
    expect(q(el, 'reinicio')).toBeNull() // nothing pending any more
    expect(input(q(el, 'seccion-stt')!, 'Pausa para cortar (ms)').value).toBe('777')
    expect(toasts[0]?.title).toBe('Gateway reiniciado')
  })

  it('shows «Reiniciando…» while it waits', async () => {
    getVoice.mockResolvedValue(config({ pending_restart: true }))
    restartGateway.mockResolvedValue({ restarting: true, supervisor: 'systemd' })
    let volver: (c: VoiceConfig) => void = () => {}
    waitForRestart.mockReturnValue(new Promise((r) => (volver = r)))
    const { el } = await mount()
    await click(q(el, 'reiniciar'))
    await click(q(el, 'aceptar'))
    expect(texto(el, 'reinicio')).toContain('Reiniciando el gateway')
    expect(q<HTMLSelectElement>(el, 'seccion-stt')!.closest('fieldset')!.disabled).toBe(true)
    volver(config())
    await tick()
    expect(q(el, 'reinicio')).toBeNull()
  })

  it('if the gateway does not come back, it says where to look', async () => {
    getVoice.mockResolvedValue(config({ pending_restart: true }))
    restartGateway.mockResolvedValue({ restarting: true, supervisor: 'systemd' })
    waitForRestart.mockResolvedValue(null)
    const { el } = await mount()
    await click(q(el, 'reiniciar'))
    await click(q(el, 'aceptar'))
    expect(texto(el, 'error-reinicio')).toBe('El gateway no ha vuelto; revisa «fogar-gw status».')
  })

  it.each([
    ['restart_unsupported', 409, 'a mano con «fogar-gw restart»'],
    ['restart_in_progress', 409, 'Ya hay un reinicio en marcha'],
    ['rate_limited', 429, 'Espera unos segundos antes de volver a reiniciar.'],
    ['config_invalid', 409, 'fogar-gw config validate'],
  ])('%s explains itself and does not wait', async (code, status, frase) => {
    getVoice.mockResolvedValue(config({ pending_restart: true }))
    restartGateway.mockRejectedValue(new ApiError('conflict', status, code, { code }))
    const { el } = await mount()
    await click(q(el, 'reiniciar'))
    await click(q(el, 'aceptar'))
    expect(texto(el, 'error-reinicio')).toContain(frase)
    expect(waitForRestart).not.toHaveBeenCalled()
    expect(q(el, 'reiniciar')).not.toBeNull() // can try again
  })
})

describe('VozView: a 401 signs out', () => {
  const signedOut = async (session: { token: string | null }, router: { currentRoute: { value: { path: string } } }) => {
    await new Promise((r) => setTimeout(r, 0)) // the navigation is not awaited by the view
    expect(session.token).toBeNull()
    expect(router.currentRoute.value.path).toBe('/conectar')
  }

  it('on load', async () => {
    getVoice.mockRejectedValue(unauthorized())
    const { session, router } = await mount()
    await tick()
    await signedOut(session, router)
  })

  it('on verify and on save', async () => {
    verifyVoice.mockRejectedValue(unauthorized())
    const first = await mount()
    await escribir(input(q(first.el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(first.el, 'comprobar'))
    await signedOut(first.session, first.router)
    expect(q(first.el, 'error')).toBeNull() // no «sesión caducada» text over a screen that is leaving

    saveVoice.mockRejectedValue(unauthorized())
    teardown()
    const second = await mount()
    await escribir(input(q(second.el, 'seccion-stt')!, 'Pausa para cortar (ms)'), '500')
    await click(boton(second.el, 'guardar'))
    await signedOut(second.session, second.router)
  })

  it('on restart, and while polling after it (which stops)', async () => {
    getVoice.mockResolvedValue(config({ pending_restart: true }))
    restartGateway.mockRejectedValueOnce(unauthorized())
    const first = await mount()
    await click(q(first.el, 'reiniciar'))
    await click(q(first.el, 'aceptar'))
    await signedOut(first.session, first.router)
    expect(waitForRestart).not.toHaveBeenCalled()

    restartGateway.mockResolvedValue({ restarting: true, supervisor: 'systemd' })
    waitForRestart.mockRejectedValue(unauthorized())
    teardown()
    const second = await mount()
    await click(q(second.el, 'reiniciar'))
    await click(q(second.el, 'aceptar'))
    await signedOut(second.session, second.router)
    expect(q(second.el, 'reinicio')?.textContent).not.toContain('Reiniciando') // not stuck waiting
  })
})

describe('VozView: leaving while a restart is pending', () => {
  it('tells the polling to stop and shows nothing afterwards', async () => {
    getVoice.mockResolvedValue(config({ pending_restart: true }))
    restartGateway.mockResolvedValue({ restarting: true, supervisor: 'systemd' })
    let volver: (c: VoiceConfig | null) => void = () => {}
    waitForRestart.mockReturnValue(new Promise((r) => (volver = r)))
    const { el, app } = await mount()
    await click(q(el, 'reiniciar'))
    await click(q(el, 'aceptar'))
    const options = waitForRestart.mock.calls[0]![1]!
    expect(options.cancelled!()).toBe(false)
    app.unmount()
    apps.splice(0)
    expect(options.cancelled!()).toBe(true)
    volver(config())
    await tick()
    expect(toasts).toHaveLength(0)
  })
})

describe('Ajustes → Voz: route', () => {
  it('is a section at /ajustes/voice, only for who may change settings', async () => {
    const { router } = await import('@/router')
    const route = router.resolve('/ajustes/voice')
    expect(route.name).toBe('ajustes-voice')
    expect(route.meta.permiso).toBe('settings')
  })
})
