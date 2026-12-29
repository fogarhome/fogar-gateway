import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/api/http'
import { createDraft, LIMITS, prepare, readAttachment } from './attachments'

vi.mock('@/api/admin', () => ({ getAttachment: vi.fn() }))
const { getAttachment } = vi.mocked(await import('@/api/admin'))
const sized = (name: string, bytes: number) => new File([new Uint8Array(bytes)], name)

describe('prepare', () => {
  it('el tipo sale de la extensión y los bytes van en base64 sin prefijo', async () => {
    expect(await prepare(new File(['hola'], 'Nota.MD'))).toEqual({ ready: { name: 'Nota.MD', mime: 'text/markdown', data: btoa('hola') }, size: 4 })
    expect((await prepare(sized('a.pdf', LIMITS.pdf_bytes))).ready.mime).toBe('application/pdf')
  })
  it.each([
    [sized('a.pdf', LIMITS.pdf_bytes + 1), /Ocupa 5,1 MB; un PDF puede llegar a 5 MB/],
    [sized('a.csv', LIMITS.text_bytes + 1), /Ocupa 257 KB; un texto puede llegar a 256 KB/],
    [sized('a.docx', 1), /expórtalo a PDF/],
    [sized('constructor', 1), /no se admite/],
    [sized('a.txt', 0), /vacío/],
    [new File(['x'], 'a.heic'), /Guárdala como JPEG/],
  ])('rechaza %o con su motivo', async (file, motivo) => {
    await expect(prepare(file)).rejects.toThrow(motivo)
  })
})

describe('createDraft', () => {
  it('como mucho cuatro, y avisa de que alguno se quedó fuera', async () => {
    const draft = createDraft()
    expect(await draft.add([1, 2, 3].map((n) => sized(`${n}.txt`, 1)))).toBe(true)
    expect(await draft.add([4, 5].map((n) => sized(`${n}.txt`, 1)))).toBe(false)
    expect(draft.files.map((f) => f.name)).toEqual(['1.txt', '2.txt', '3.txt', '4.txt'])
    expect(draft.sendable).toBe(true)
  })
  it('entre todos no pueden pasar del total', async () => {
    const draft = createDraft()
    await draft.add([sized('a.pdf', 4e6), sized('b.pdf', 4e6)])
    expect(draft.problem).toMatch(/Entre todos ocupan 7,7 MB y el máximo son 6 MB/)
    expect(draft.sendable).toBe(false)
    draft.remove([draft.files[0]!.key])
    expect(draft.sendable).toBe(true)
  })
})

describe('readAttachment', () => {
  beforeEach(() => void getAttachment.mockReset())
  it('dos a la vez como mucho, y lo leído no se vuelve a pedir', async () => {
    let active = 0
    let most = 0
    getAttachment.mockImplementation(async () => {
      most = Math.max(most, ++active)
      await new Promise((r) => setTimeout(r, 2))
      active -= 1
      return new Blob(['x'])
    })
    await Promise.all([1, 2, 3, 4, 5].map((n) => readAttachment('c', 'm', n)))
    await readAttachment('c', 'm', 1)
    expect(most).toBe(2)
    expect(getAttachment).toHaveBeenCalledTimes(5)
  })
  it('un fallo no se guarda; si están ocupadas, reintenta', async () => {
    getAttachment.mockRejectedValueOnce(new ApiError('not-found', 404, 'attachment_not_found'))
    await expect(readAttachment('c', 'm2', 0)).rejects.toThrow()
    getAttachment.mockRejectedValueOnce(new ApiError('too-many', 429, 'too_many_transfers')).mockResolvedValue(new Blob(['x']))
    expect((await readAttachment('c', 'm2', 0)).size).toBe(1)
    expect(getAttachment).toHaveBeenCalledTimes(3)
  })
})
