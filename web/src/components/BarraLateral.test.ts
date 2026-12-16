import { createPinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { useSessionStore } from '@/stores/session'
import BarraLateral from './BarraLateral.vue'

vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/', meta: {} }),
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  RouterLink: { props: ['to'], template: '<a><slot /></a>' },
}))

const montados: { unmount: () => void }[] = []

function montar(props: { nombre?: string; version?: string }) {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp({ render: () => h(BarraLateral, props) }).use(createPinia())
  app.mount(el)
  montados.push(app)
  return el
}

afterEach(() => {
  montados.splice(0).forEach((a) => a.unmount())
  document.body.innerHTML = ''
})

describe('BarraLateral: pie con la casa y la versión', () => {
  it('muestra «casa · vX» cuando hay nombre y versión', async () => {
    const el = montar({ nombre: 'Casa Garre', version: '5.0.0' })
    await nextTick()
    const pie = el.querySelector('.pie .fg-meta')?.textContent?.trim()
    expect(pie).toBe('Casa Garre · v5.0.0')
  })

  it('sin nombre muestra solo la versión', async () => {
    const el = montar({ version: '5.0.0' })
    await nextTick()
    expect(el.querySelector('.pie .fg-meta')?.textContent?.trim()).toBe('v5.0.0')
  })
})

describe('BarraLateral: «Casa» para quien puede verla (#464)', () => {
  const MIEMBRO = { id: 'u2', username: 'ana', display_name: 'Ana', role: 'member' as const }
  const enlaces = (el: HTMLElement) => [...el.querySelectorAll('.enlaces > *')].map((a) => a.textContent?.trim())

  it('un miembro con home:control ve «Casa», pero no lo del hogar entero', async () => {
    const el = montar({})
    useSessionStore().signIn('tok', 'd1', MIEMBRO, false, ['conversations:write', 'home:control'])
    await nextTick()
    expect(enlaces(el)).toEqual(['Conversaciones', 'Casa', 'Mis dispositivos', 'Mi vocabulario'])
  })

  it('un miembro sin home:read ni home:control no la ve', async () => {
    const el = montar({})
    useSessionStore().signIn('tok', 'd1', MIEMBRO, false, ['conversations:write'])
    await nextTick()
    expect(enlaces(el)).toEqual(['Conversaciones', 'Mis dispositivos', 'Mi vocabulario'])
  })

  it('quien cuida del hogar (manage) la sigue viendo', async () => {
    const el = montar({})
    useSessionStore().signIn('tok', 'd1', { ...MIEMBRO, role: 'admin' }, false, [], ['read', 'operate', 'sensitive', 'manage'])
    await nextTick()
    expect(enlaces(el)).toContain('Casa')
    expect(enlaces(el)).toContain('Estado')
  })

  it('«Ajustes» solo con manage', async () => {
    const el = montar({})
    const sesion = useSessionStore()
    sesion.signIn('tok', 'd1', { ...MIEMBRO, role: 'admin' }, false, [], ['read', 'operate', 'sensitive', 'manage'])
    await nextTick()
    expect(enlaces(el)).toContain('Ajustes')
    // En el móvil va al menú de la cabecera, no a la barra de abajo.
    expect([...el.querySelectorAll('.inferior > *')].map((a) => a.textContent?.trim())).not.toContain('Ajustes')
    sesion.setLevels(['read', 'operate', 'sensitive'])
    await nextTick()
    expect(enlaces(el)).not.toContain('Ajustes')
  })

  it('un administrador cuyo aparato no llega a manage no ve lo del hogar: manda el gateway, no el rol', async () => {
    const el = montar({})
    useSessionStore().signIn('tok', 'd1', { ...MIEMBRO, role: 'admin' }, false, ['conversations:write'], ['read', 'operate'])
    await nextTick()
    expect(enlaces(el)).toEqual(['Conversaciones', 'Mis dispositivos', 'Mi vocabulario'])
  })
})
