import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { ApiError } from '@/api/http'
import type { Conversation } from '@/api/types'
import { clearToasts, toasts } from '@/lib/toasts'
import { type Permission, useSessionStore } from '@/stores/session'
import MenuConversacion from './MenuConversacion.vue'

vi.mock('@/api/admin', () => ({ listConversations: vi.fn(), archiveConversation: vi.fn(), deleteConversation: vi.fn() }))
const admin = vi.mocked(await import('@/api/admin'))
const flush = async () => {
  for (let i = 0; i < 12; i++) await nextTick()
}

async function mount(extra: Partial<Conversation> = {}, permisos: Permission[] = ['chat']) {
  const el = document.createElement('div')
  document.body.replaceChildren(el)
  const pinia = createPinia()
  const salir = vi.fn()
  createApp(MenuConversacion, { conversacion: { id: 'c1', owner_user_id: 'u1', ...extra } as Conversation, titulo: 'Compra', onSalir: salir }).use(pinia).mount(el)
  useSessionStore(pinia).signIn('tok', 'dev1', { id: 'u1', username: 'ana', display_name: 'Ana', role: 'member' }, false, permisos)
  await flush()
  el.querySelector('button')?.click()
  await flush()
  const opcion = (id: string) => document.querySelector<HTMLButtonElement>(`[data-testid=${id}]`)
  const confirmar = async () => {
    opcion('eliminar')!.click()
    await flush()
    const dialogo = document.querySelector('dialog, [role=alertdialog], [role=dialog]')!
    const texto = dialogo.textContent!
    ;[...dialogo.querySelectorAll('button')].find((b) => b.textContent!.trim() === 'Eliminar')!.click()
    await flush()
    return texto
  }
  return { el, salir, opcion, confirmar }
}

beforeEach(() => {
  vi.resetAllMocks()
  admin.listConversations.mockResolvedValue([])
  clearToasts()
})

describe('MenuConversacion', () => {
  it('una de la casa solo la elimina quien tiene el permiso; archivar dice que es para todos', async () => {
    const sin = await mount({ owner_user_id: null })
    expect(sin.opcion('eliminar')).toBeNull()
    expect(sin.opcion('archivar')!.textContent).toContain('Archivar para toda la casa')
    const con = await mount({ owner_user_id: null }, ['chat', 'chat.delete'])
    expect(await con.confirmar()).toContain('deja de estar para todos')
    expect(admin.deleteConversation).toHaveBeenCalledWith('c1')
  })

  it('archivar se puede deshacer', async () => {
    const { opcion, salir } = await mount()
    opcion('archivar')!.click()
    await flush()
    expect(admin.archiveConversation).toHaveBeenLastCalledWith('c1', true)
    expect(salir).toHaveBeenCalled()
    expect(toasts[0]!.title).toBe('Archivada')
    toasts[0]!.action!.run()
    await flush()
    expect(admin.archiveConversation).toHaveBeenLastCalledWith('c1', false)
  })

  it('eliminar pregunta antes; si ya no existía, está hecho', async () => {
    const { opcion, confirmar } = await mount()
    expect(opcion('eliminar')).not.toBeNull()
    expect(admin.deleteConversation).not.toHaveBeenCalled()
    admin.deleteConversation.mockRejectedValue(new ApiError('not-found', 404, 'Conversation not found'))
    expect(await confirmar()).toContain('no se puede recuperar')
    expect(toasts.map((t) => t.title)).toEqual(['Eliminada'])
  })

  it.each([
    [503, 'orchestrator_unavailable', 'No se ha eliminado «Compra»'],
    [503, 'conversation_delete_unconfirmed', 'Eliminando «Compra»'],
    [0, 'No llego al gateway', 'No se sabe si se ha eliminado «Compra»'],
    [500, 'Internal Server Error', 'No se sabe si se ha eliminado «Compra»'],
  ])('%i %s: «%s»', async (status, code, titulo) => {
    const { confirmar } = await mount()
    admin.deleteConversation.mockRejectedValue(new ApiError('server', status, code))
    await confirmar()
    expect(toasts.map((t) => t.title)).toEqual([titulo])
  })
})
