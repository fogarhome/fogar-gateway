import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ApiError } from '@/api/http'
import type { GatewayState, PluginJob, PluginOverview } from '@/api/types'
import { useLiveStore } from '@/stores/live'

vi.mock('@/api/plugin', () => ({ getPlugin: vi.fn(), checkPlugin: vi.fn(), installPlugin: vi.fn() }))
vi.mock('@/api/admin', () => ({ getAgentsExecution: vi.fn(), getIsolation: vi.fn(), setIsolation: vi.fn() }))
const { getAgentsExecution, getIsolation, setIsolation } = vi.mocked(await import('@/api/admin'))
const api = await import('@/api/plugin')
const getPlugin = vi.mocked(api.getPlugin)
const checkPlugin = vi.mocked(api.checkPlugin)
const installPlugin = vi.mocked(api.installPlugin)
import OrquestadorView from './OrquestadorView.vue'

const NOTAS_MALAS = '<script>window.__pwned = true</script><img src=x onerror="window.__pwned = true">'
const vista = (p: Partial<PluginOverview> = {}): PluginOverview => ({
  installed: '0.2.0',
  latest: '0.3.0',
  available: [
    { version: '0.3.0', published_at: '2026-12-01T10:00:00Z', notes: NOTAS_MALAS },
    { version: '0.2.0', published_at: '2026-11-20T10:00:00Z', notes: '' },
  ],
  can_install: true,
  job: null,
  checked_at: '2026-12-07T09:00:00+00:00',
  ...p,
})
const estado = (job?: PluginJob | null) =>
  ({
    gateway: { started_at: 'x', uptime_s: 1 },
    services: { orchestrator: { state: 'CONNECTED', last_error: null }, stt: {}, tts: {} },
    totals: {},
    sessions: [],
    tools: { status: 'ok', version: '0.2.0', families: {}, unknown_tools: [], devices: 0, latest: '0.3.0', job: job ?? null },
  }) as unknown as GatewayState

const apps: { unmount: () => void }[] = []
async function mount() {
  const pinia = createPinia()
  const el = document.createElement('div')
  document.body.appendChild(el)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: OrquestadorView }, { path: '/ajustes', component: { template: '<p />' } }] })
  await router.push('/')
  const app = createApp(OrquestadorView).use(pinia).use(router)
  app.mount(el)
  apps.push(app)
  useLiveStore(pinia).state = estado()
  await tick()
  return { el, live: useLiveStore(pinia) }
}
const tick = async () => {
  for (let i = 0; i < 10; i++) await nextTick()
}
const texto = (el: Element, id: string) => el.querySelector(`[data-testid="${id}"]`)?.textContent?.replace(/\s+/g, ' ').trim()
const click = (el: Element | null | undefined) => (el as HTMLElement).click()

const AJUSTES = [
  { key: 'tools.sessions.visibility', current: 'agent', proposed: 'self' },
  { key: 'tools.agentToAgent.enabled', current: null, proposed: false },
  { key: 'tools.elevated.enabled', current: false, proposed: false },
]
beforeEach(() => {
  setIsolation.mockReset()
  getIsolation.mockResolvedValue({ settings: AJUSTES, applied: true })
  apps.splice(0).forEach((a) => a.unmount())
  document.body.innerHTML = ''
  vi.clearAllMocks()
  delete (window as { __pwned?: boolean }).__pwned
  getPlugin.mockResolvedValue(vista())
  getAgentsExecution.mockResolvedValue([])
})

describe('OrquestadorView: versiones', () => {
  it('la instalada y las publicadas; las notas, plegadas y como texto: un <script> no se ejecuta', async () => {
    const { el } = await mount()
    expect(texto(el, 'instalada')).toBe('0.2.0')
    expect([...el.querySelectorAll('[data-testid="version"] .numero')].map((n) => n.textContent)).toEqual(['0.3.0', '0.2.0'])
    const notas = el.querySelector('[data-testid="notas"]')!
    expect(notas.closest('details')?.open).toBe(false)
    expect(notas.textContent).toBe(NOTAS_MALAS)
    expect(notas.querySelector('script, img')).toBeNull()
    expect((window as { __pwned?: boolean }).__pwned).toBeUndefined()
    // Solo la que no está instalada se ofrece.
    expect([...el.querySelectorAll('[data-testid="instalar"]')].map((b) => b.textContent?.trim())).toEqual(['Instalar 0.3.0'])
  })

  it('«Comprobar ahora» pregunta ya a GitHub', async () => {
    checkPlugin.mockResolvedValue(vista({ warning: 'github_unavailable' }))
    const { el } = await mount()
    expect(el.querySelector('[data-testid="github"]')).toBeNull()
    click([...el.querySelectorAll('button')].find((b) => b.textContent?.includes('Comprobar ahora')))
    await tick()
    expect(checkPlugin).toHaveBeenCalledOnce()
    expect(texto(el, 'github')).toContain('GitHub no ha respondido')
  })
})

describe('OrquestadorView: instalar', () => {
  it('pide confirmación (foco en Cancelar) y solo al aceptar instala', async () => {
    installPlugin.mockResolvedValue({ version: '0.3.0', status: 'installing', started_at: '2026-12-07T09:01:00+00:00' })
    const { el } = await mount()
    click(el.querySelector('[data-testid="instalar"]'))
    await tick()
    const dialogo = el.querySelector('[role="alertdialog"]')!
    expect(dialogo.getAttribute('aria-modal')).toBe('true')
    expect(dialogo.textContent).toContain('¿Instalar el plugin Fogar 0.3.0?')
    expect(dialogo.textContent).toContain('puede fallar una vez')
    expect(document.activeElement?.textContent).toBe('Cancelar')
    expect(installPlugin).not.toHaveBeenCalled()

    click(el.querySelector('[data-testid="aceptar"]'))
    await tick()
    expect(installPlugin).toHaveBeenCalledWith('0.3.0', false)
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(texto(el, 'progreso')).toContain('Instalando el plugin 0.3.0')
    // El botón de origen se desactiva y luego desaparece: el foco no se pierde en <body>.
    expect(document.activeElement?.getAttribute('data-testid')).toBe('progreso')
  })

  it('justo tras el 202 gana la instalación nueva aunque el stream aún traiga la anterior', async () => {
    const nueva: PluginJob = { version: '0.3.0', status: 'installing', started_at: '2026-12-07T09:01:00+00:00' }
    installPlugin.mockResolvedValue(nueva)
    const { el, live } = await mount()
    live.state = estado({ version: '0.2.0', status: 'failed', reason: 'not_applied', started_at: '2026-12-07T09:00:00+00:00' })
    await tick()
    click(el.querySelector('[data-testid="instalar"]'))
    await tick()
    click(el.querySelector('[data-testid="aceptar"]'))
    await tick()
    expect(texto(el, 'progreso')).toContain('Instalando el plugin 0.3.0')

    getPlugin.mockResolvedValue(vista({ installed: '0.3.0' }))
    live.state = estado({ ...nueva, status: 'done' })
    await tick()
    expect(texto(el, 'progreso')).toBe('Plugin 0.3.0 instalado.')
    expect(texto(el, 'instalada')).toBe('0.3.0')
  })

  it('Cancelar (o Escape) no instala nada', async () => {
    const { el } = await mount()
    click(el.querySelector('[data-testid="instalar"]'))
    await tick()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await tick()
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(installPlugin).not.toHaveBeenCalled()
  })

  it('el progreso sigue al stream hasta done y entonces relee la instalada', async () => {
    const { el, live } = await mount()
    const progreso = el.querySelector('[data-testid="progreso"]')!
    expect(progreso.getAttribute('role')).toBe('status') // implica aria-live=polite
    const job: PluginJob = { version: '0.3.0', status: 'installing', started_at: '2026-12-07T09:01:00+00:00' }
    live.state = estado(job)
    await tick()
    expect(texto(el, 'progreso')).toContain('Instalando el plugin 0.3.0')
    expect(el.querySelector<HTMLButtonElement>('[data-testid="instalar"]')?.disabled).toBe(true)

    getPlugin.mockResolvedValue(vista({ installed: '0.3.0', job: { ...job, status: 'done' } }))
    live.state = estado({ ...job, status: 'done', finished_at: '2026-12-07T09:02:00+00:00' })
    await tick()
    expect(texto(el, 'progreso')).toBe('Plugin 0.3.0 instalado.')
    expect(getPlugin).toHaveBeenCalledTimes(2)
    expect(texto(el, 'instalada')).toBe('0.3.0')
  })

  it('un fallo llega con su motivo en claro', async () => {
    const { el, live } = await mount()
    live.state = estado({ version: '0.3.0', status: 'failed', reason: 'not_applied', started_at: 'a', finished_at: 'b' })
    await tick()
    expect(texto(el, 'progreso')).toContain('Se aplicará al reiniciar OpenClaw')
  })

  it('los permisos nuevos se enseñan y solo su botón los acepta', async () => {
    const { el, live } = await mount()
    expect(el.querySelector('[data-testid="permisos"]')).toBeNull()
    live.state = estado({ version: '0.3.0', status: 'failed', reason: 'consent_required', consent: { tools: ['ha_act'], other: ['hooks'] }, started_at: 'a', finished_at: 'b' })
    await tick()
    expect(texto(el, 'permisos')).toContain('ha_act')
    expect(texto(el, 'permisos')).toContain('hooks')
    expect(installPlugin).not.toHaveBeenCalled()
    installPlugin.mockResolvedValue({ version: '0.3.0', status: 'installing', started_at: 'c' })
    click(el.querySelector('[data-testid="aceptar-permisos"]'))
    await tick()
    expect(installPlugin).toHaveBeenCalledExactlyOnceWith('0.3.0', true)
    expect(el.querySelector('[data-testid="permisos"]')).toBeNull()
  })
})

describe('OrquestadorView: sin poder instalar desde aquí', () => {
  it.each([
    ['remote_orchestrator', 'OpenClaw está en otra máquina'],
    ['openclaw_not_found', 'No encuentro el comando de OpenClaw'],
  ])('%s: explica qué hacer y enseña el comando a mano, copiable', async (reason, frase) => {
    getPlugin.mockResolvedValue(vista({ can_install: false, reason }))
    const { el } = await mount()
    expect(el.querySelector('[data-testid="instalar"]')).toBeNull()
    expect(texto(el, 'manual')).toContain(frase)
    const comandos = el.querySelector<HTMLTextAreaElement>('[data-testid="manual"] textarea')!
    expect(comandos.readOnly).toBe(true)
    expect(comandos.value).toContain('openclaw plugins install npm-pack:./fogarhome-openclaw-plugin-fogar-0.3.0.tgz --force')
  })
})

describe('OrquestadorView: errores con texto fijo', () => {
  it.each([
    [409, 'install_in_progress', 'Ya hay una instalación en marcha'],
    [422, 'unknown_version', 'ya no está entre las publicadas'],
    [503, 'cannot_install', 'no se puede instalar'],
    [503, 'audit_unavailable', 'no se ha instalado nada'],
  ])('%i %s', async (status, code, frase) => {
    installPlugin.mockRejectedValue(new ApiError('conflict', status, code, { code, message: 'SECRETO del servidor' }))
    const { el } = await mount()
    click(el.querySelector('[data-testid="instalar"]'))
    await tick()
    click(el.querySelector('[data-testid="aceptar"]'))
    await tick()
    const error = el.querySelector('[data-testid="error"]')!
    expect(error.getAttribute('role')).toBe('alert')
    expect(error.textContent).toContain(frase)
    expect(el.textContent).not.toContain('SECRETO')
    expect(el.textContent).not.toContain(code)
  })

  it('si no se puede leer, lo dice sin el detail del servidor', async () => {
    getPlugin.mockRejectedValue(new ApiError('forbidden', 403, 'missing_scope'))
    const { el } = await mount()
    expect(texto(el, 'error')).toBe('Este aparato no tiene permiso para gestionar el plugin.')
  })
})

describe('OrquestadorView: dónde ejecuta cada agente', () => {
  it('lo dice de cada uno', async () => {
    getAgentsExecution.mockResolvedValue([
      { agent: 'dev', terminal: 'server', files: 'server' },
      { agent: 'tele', terminal: 'none', files: 'none' },
    ])
    const { el } = await mount()
    expect(texto(el, 'agentes')).toBe('devEn el servidor, sin cajateleSin terminal')
  })

  it('si OpenClaw no contesta, lo dice, deja reintentar y el plugin sigue', async () => {
    getAgentsExecution.mockRejectedValueOnce(new Error('caído'))
    const { el } = await mount()
    expect(el.textContent).toContain('No pude leerlo de OpenClaw.')
    expect(texto(el, 'instalada')).toBe('0.2.0')
    getAgentsExecution.mockResolvedValue([{ agent: 'dev', terminal: 'sandbox', files: 'sandbox' }])
    click([...el.querySelectorAll('button')].find((b) => b.textContent?.includes('Reintentar')))
    await tick()
    expect(texto(el, 'agentes')).toBe('devEn una caja')
  })
})

describe('Separar a los agentes', () => {
  it('enseña los tres y no cambia nada hasta confirmar', async () => {
    setIsolation.mockResolvedValue({ settings: AJUSTES.map((a) => ({ ...a, current: a.proposed })), applied: true })
    const { el } = await mount()
    expect(texto(el, 'aislar')).toBe('Leer otras conversacionesAbiertoHablar con otros agentesSin cerrar (lo que traiga OpenClaw)Salir de su cajaCerrado')
    const boton = (t: string) => [...document.querySelectorAll('button')].filter((b) => b.textContent?.trim() === t).at(-1)
    click(el.querySelector('[data-testid=separar]'))
    await tick()
    expect(document.body.textContent).toContain('tampoco los tuyos')
    click(boton('Cancelar'))
    await tick()
    expect(setIsolation).not.toHaveBeenCalled()
    click(el.querySelector('[data-testid=separar]'))
    await tick()
    click(boton('Cerrar los tres'))
    await tick()
    expect(setIsolation).toHaveBeenCalledOnce()
    expect(el.textContent).toContain('Los tres están cerrados.')
  })

  it('dice si la conversación del hogar está parada, y deja de decirlo al cerrarlos', async () => {
    getIsolation.mockResolvedValue({ settings: AJUSTES, applied: true, home: 'not_isolated' })
    setIsolation.mockResolvedValue({ settings: AJUSTES.map((a) => ({ ...a, current: a.proposed })), applied: true, home: 'isolated' })
    const { el } = await mount()
    expect(texto(el, 'hogar-parado')).toContain('no atiende la conversación del hogar')
    click(el.querySelector('[data-testid=separar]'))
    await tick()
    click([...document.querySelectorAll('button')].filter((b) => b.textContent?.trim() === 'Cerrar los tres').at(-1))
    await tick()
    expect(el.querySelector('[data-testid=hogar-parado]')).toBeNull()
  })
})
