import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useSessionStore } from './session'

const SITO = { id: 'u1', username: 'sito', display_name: 'Sito', role: 'owner' as const }

describe('sesión (4.0)', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    setActivePinia(createPinia())
  })

  it('guarda token, dispositivo, persona y permisos, y los olvida al salir', () => {
    const s = useSessionStore()
    s.signIn('fgr_tok', 'dev-1', SITO, true, ['chat', 'settings'])
    setActivePinia(createPinia())
    const otra = useSessionStore()
    expect([otra.token, otra.deviceId, otra.user?.username]).toEqual(['fgr_tok', 'dev-1', 'sito'])
    expect(otra.can('settings')).toBe(true) // se recuerdan: la guarda del router decide antes de que conteste /auth/me
    otra.setPermissions(['chat']) // le cambiaron el rol
    expect(otra.can('settings')).toBe(false)
    otra.signOut()
    expect(otra.permissions).toEqual(['chat'])
    expect(localStorage.length + sessionStorage.length).toBe(0)
  })

  it('manda lo que diga el gateway, no el nombre del rol', () => {
    const s = useSessionStore()
    s.signIn('fgr_tok', 'dev-1', SITO, false, ['chat'])
    expect(s.can('people')).toBe(false)
  })

  it('empieza por la primera pantalla que puede ver', () => {
    const s = useSessionStore()
    s.signIn('fgr_tok', 'dev-1', SITO, false, ['chat', 'status'])
    expect(s.inicio).toBe('/')
    s.setPermissions(['house.view'])
    expect(s.inicio).toBe('/casa')
    s.setPermissions([])
    expect(s.inicio).toBe('/dispositivos')
  })

  it('sin recordar, solo en esta pestaña; el token de la 3.x se olvida', () => {
    localStorage.setItem('fogar.adminToken', 'viejo')
    const s = useSessionStore()
    expect(s.token).toBeNull()
    expect(localStorage.getItem('fogar.adminToken')).toBeNull()
    s.signIn('fgr_tok', 'dev-1', SITO, false)
    expect(localStorage.getItem('fogar.session')).toBeNull()
    expect(sessionStorage.getItem('fogar.session')).not.toBeNull()
  })

  it('salir en una pestaña no borra la sesión que guardó otra al volver a entrar', () => {
    const vieja = useSessionStore()
    vieja.signIn('fgr_viejo', 'dev-1', SITO, false)
    localStorage.setItem('fogar.session', JSON.stringify({ token: 'fgr_nuevo', deviceId: 'dev-1', user: SITO }))
    vieja.signOut() // su token ya no vale: 401
    expect(sessionStorage.length).toBe(0)
    expect(localStorage.getItem('fogar.session')).toContain('fgr_nuevo')
  })

  it('«Salir» no deja ninguna sesión guardada, tampoco la de otra pestaña, y conserva el id del navegador', () => {
    const s = useSessionStore()
    s.signIn('fgr_mio', 'dev-1', SITO, false)
    localStorage.setItem('fogar.session', JSON.stringify({ token: 'fgr_otra', deviceId: 'dev-2', user: SITO }))
    localStorage.setItem('fogar.installation', 'x'.repeat(32))
    s.signOutAll()
    expect(s.token).toBeNull()
    expect(sessionStorage.length).toBe(0)
    expect(localStorage.getItem('fogar.session')).toBeNull()
    expect(localStorage.getItem('fogar.installation')).not.toBeNull()
  })

  it('una sesión guardada sin permisos (de antes) sigue valiendo', () => {
    localStorage.setItem('fogar.session', JSON.stringify({ token: 't', deviceId: 'd', user: { ...SITO, role: 'member' } }))
    const s = useSessionStore()
    expect(s.token).toBe('t')
    expect(s.permissions).toEqual(['chat']) // hasta que conteste /auth/me solo se enseña lo de cualquiera
  })
})
