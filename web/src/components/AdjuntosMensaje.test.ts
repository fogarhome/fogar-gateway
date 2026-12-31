import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { getAttachment } from '@/api/admin'
import type { Attachment } from '@/api/types'
import AdjuntosMensaje from './AdjuntosMensaje.vue'

vi.mock('@/api/admin', () => ({ getAttachment: vi.fn(() => new Promise(() => {})) }))

function mount(...adjuntos: Partial<Attachment>[]) {
  const base = { index: 0, name: 'informe.pdf', mime: 'application/pdf', size: 2048 }
  const el = document.createElement('div')
  createApp({ render: () => h(AdjuntosMensaje, { conversacion: 'c', mensaje: 'm', adjuntos: adjuntos.map((a) => ({ ...base, ...a })) }) }).mount(el)
  return el
}

describe('AdjuntosMensaje', () => {
  beforeEach(() => vi.clearAllMocks())

  it('un archivo guardado se ofrece para descargar', () => {
    const el = mount({})
    expect(el.querySelector('button.archivo')?.getAttribute('aria-label')).toBe('Descargar informe.pdf')
    expect(el.textContent).toContain('2 KB')
  })

  it.each([
    [{ index: null, size: 0, error: 'attachment_pending' }, 'todavía no ha llegado'],
    [{ error: 'attachment_not_delivered' }, 'no ha llegado'],
    [{ error: 'attachment_too_large' }, 'hasta 6 MB'],
    [{ error: 'attachment_not_allowed' }, 'no permite'],
    [{ error: 'uno_nuevo' }, 'no ha llegado'],
  ])('uno que no se puede ver dice qué le pasa y no se pide: %o', async (archivo, frase) => {
    const el = mount(archivo, { ...archivo, name: 'foto.png', mime: 'image/png' })
    await nextTick()
    expect(el.querySelectorAll('button.archivo, button.foto')).toHaveLength(0)
    expect([...el.querySelectorAll('.nombre')].map((p) => p.textContent)).toEqual(['informe.pdf', 'foto.png'])
    expect(el.textContent).toContain(frase)
    expect(el.textContent).not.toContain('Descargando')
    expect(getAttachment).not.toHaveBeenCalled()
  })
})
