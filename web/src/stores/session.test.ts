import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useSessionStore } from './session'

const SITO = { id: 'u1', username: 'sito', display_name: 'Sito', role: 'owner' as const }
const TODO = ['read', 'operate', 'sensitive', 'manage']

describe('sesión (4.0)', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    setActivePinia(createPinia())
  })

  it('guarda token, dispositivo y persona, y sabe si cuida del hogar por los niveles que da el gateway', () => {
    const s = useSessionStore()
    s.signIn('fgr_tok', 'dev-1', SITO, true, [], TODO)
    expect(s.isAdmin).toBe(true)
    setActivePinia(createPinia())
    const otra = useSessionStore()
    expect([otra.token, otra.deviceId, otra.user?.username]).toEqual(['fgr_tok', 'dev-1', 'sito'])
    expect(otra.levels).toEqual(TODO) // se recuerdan: la guarda del router decide antes de que conteste /auth/me
    expect(otra.isAdmin).toBe(true)
    otra.setLevels(['read', 'operate']) // bajaron el rol, o este aparato no tiene home:admin
    expect(otra.isAdmin).toBe(false)
    otra.signOut()
    expect(otra.levels).toEqual([])
    expect(localStorage.length + sessionStorage.length).toBe(0)
  })

  it('el rol no hace de admin: dueño sin `manage` (un aparato sin home:admin) no cuida del hogar', () => {
    const s = useSessionStore()
    s.signIn('fgr_tok', 'dev-1', SITO, false, [], ['read', 'operate'])
    expect(s.isAdmin).toBe(false)
    s.setUser({ ...SITO, role: 'owner' })
    expect(s.isAdmin).toBe(false)
    // y al revés: lo que diga el gateway, aunque el rol que guarda la web sea de miembro
    s.setLevels(TODO)
    s.setUser({ ...SITO, role: 'member' })
    expect(s.isAdmin).toBe(true)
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

  it('guarda los scopes de este aparato: ve la casa quien cuida del hogar o tiene home:read o home:control (#464)', () => {
    const MIEMBRO = { ...SITO, role: 'member' as const }
    const s = useSessionStore()
    s.signIn('fgr_tok', 'dev-1', MIEMBRO, true, ['conversations:read', 'conversations:write'])
    expect(s.canSeeCasa).toBe(false)
    s.setScopes(['conversations:write', 'home:control'])
    expect(s.canSeeCasa).toBe(true)
    // Se recuerdan: al recargar, la guarda de /casa decide antes de que conteste /auth/me.
    setActivePinia(createPinia())
    const otra = useSessionStore()
    expect(otra.scopes).toEqual(['conversations:write', 'home:control'])
    expect(otra.canSeeCasa).toBe(true)
    otra.setScopes(['home:read'])
    expect(otra.canSeeCasa).toBe(true)
    otra.setScopes([])
    expect(otra.canSeeCasa).toBe(false)
    otra.setLevels(TODO)
    expect(otra.canSeeCasa).toBe(true)
    otra.signOut()
    expect(otra.scopes).toEqual([])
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

  it('una sesión guardada sin scopes (de antes) sigue valiendo', () => {
    localStorage.setItem('fogar.session', JSON.stringify({ token: 't', deviceId: 'd', user: { ...SITO, role: 'member' } }))
    const s = useSessionStore()
    expect(s.token).toBe('t')
    expect(s.scopes).toEqual([])
    expect(s.levels).toEqual([]) // hasta que conteste /auth/me no se enseña lo de admin
    expect(s.isAdmin).toBe(false)
    expect(s.canSeeCasa).toBe(false)
  })
})
