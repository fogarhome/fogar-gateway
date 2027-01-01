import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { getAttachment } from '@/api/admin'
import type { ChatLine } from '@/lib/chat'
import MensajeVivo from './MensajeVivo.vue'

vi.mock('@/api/admin', () => ({ getAttachment: vi.fn(() => Promise.reject(new Error('sin red'))) }))

function mount(linea: Partial<ChatLine>) {
  const el = document.createElement('div')
  const base: ChatLine = { key: 't-1', role: 'assistant', turnId: 't-1', text: '', at: null, state: 'ended', reason: 'done', steps: [] }
  createApp({ render: () => h(MensajeVivo, { linea: { ...base, ...linea }, ahora: new Date(0), conversacion: 'c' }) }).mount(el)
  return el
}
const foto = { index: 0, name: 'a.png', mime: 'image/png', size: 9 }

describe('MensajeVivo: los archivos de una respuesta en vivo', () => {
  beforeEach(() => vi.clearAllMocks())

  it('se ven sin «(sin texto)» y cada uno se pide con su mensaje, aunque repitan `index`', async () => {
    const el = mount({
      attachments: [
        { ...foto, message_id: 'a7' },
        { ...foto, name: 'b.pdf', mime: 'application/pdf', message_id: 'a8' },
        { ...foto, name: 'c.pdf', index: null, size: 0, error: 'attachment_pending' },
      ],
    })
    await nextTick()
    expect(el.textContent).not.toContain('(sin texto)')
    expect(el.textContent).toContain('El archivo todavía no ha llegado.')
    el.querySelector<HTMLButtonElement>('[aria-label="Descargar b.pdf"]')!.click()
    expect(vi.mocked(getAttachment).mock.calls.map((c) => c.slice(0, 3))).toEqual([['c', 'a7', 0], ['c', 'a8', 0]])
  })

  it('los de un aviso de otra conversación se piden en la suya', async () => {
    mount({ otherConversation: 'otra', attachments: [{ ...foto, message_id: 'a9' }] })
    await nextTick()
    expect(vi.mocked(getAttachment).mock.calls.map((c) => c.slice(0, 3))).toEqual([['otra', 'a9', 0]])
  })

  it('una sin texto ni archivos lo sigue diciendo', () => {
    expect(mount({}).textContent).toContain('(sin texto)')
  })
})
