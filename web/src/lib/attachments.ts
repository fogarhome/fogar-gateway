import { reactive } from 'vue'
import { getAttachment } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { OutgoingAttachment } from '@/api/types'

// Archivos de un mensaje (docs/client-protocol.md §16): se preparan aquí antes de enviar y, ya
// enviados, se piden con el Bearer. Van como `data:` porque la CSP de la web no admite `blob:`.

/** Los topes del gateway (`LIMITS` de services/attachments.py; los compara tests/unit/test_attachments.py). */
export const LIMITS = {
  count: 4,
  total_bytes: 6291456,
  image_bytes: 250000,
  image_side: 1200,
  pdf_bytes: 5242880,
  text_bytes: 262144,
}
/** Lo que ofrece el selector de archivos. */
export const ACCEPT = 'image/*,.heic,.heif,.pdf,.txt,.md,.csv,.json'
const TEXT_MIME: Record<string, string> = { txt: 'text/plain', md: 'text/markdown', csv: 'text/csv', json: 'application/json' }

export interface DraftFile {
  key: number
  name: string
  size: number
  /** Listo para enviar; `null` mientras se prepara o si no vale (`error`). */
  ready: OutgoingAttachment | null
  /** Miniatura, solo en las imágenes. */
  preview?: string
  error?: string
}

export function formatSize(bytes: number): string {
  // De 1024 y hacia arriba: uno que se pasa por poco no se lee igual que su tope («5 MB»).
  if (bytes > 1024 * 1000) return `${String(Math.ceil((bytes / 1024 / 1024) * 10) / 10).replace('.', ',')} MB`
  return `${Math.ceil(bytes / 1024)} KB`
}

function dataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as string)
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}

/**
 * Siempre se vuelve a guardar en JPEG, también la que ya cabe: así la orientación queda en los
 * píxeles y no viaja dónde se hizo la foto. Un modelo puede perder una más grande sin avisar.
 */
async function shrink(file: File): Promise<Blob> {
  const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' })
  try {
    for (let scale = Math.min(1, LIMITS.image_side / Math.max(bitmap.width, bitmap.height)); scale > 0.01; scale *= 0.8) {
      const canvas = document.createElement('canvas')
      canvas.width = Math.max(1, Math.round(bitmap.width * scale))
      canvas.height = Math.max(1, Math.round(bitmap.height * scale))
      const context = canvas.getContext('2d')!
      context.fillStyle = '#fff' // JPEG no tiene transparencia
      context.fillRect(0, 0, canvas.width, canvas.height)
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
      for (const quality of [0.88, 0.78, 0.68, 0.58]) {
        const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality))
        if (blob && blob.size <= LIMITS.image_bytes) return blob
      }
    }
  } finally {
    bitmap.close()
  }
  throw new Error('too_large')
}

/** Deja `file` como lo admite el gateway. Lanza un `Error` con la frase para la persona. */
export async function prepare(file: File): Promise<{ ready: OutgoingAttachment; size: number; preview?: string }> {
  const extension = /\.([^.]+)$/.exec(file.name)?.[1]?.toLowerCase() ?? ''
  if (!file.size) throw new Error('Está vacío.')
  const pack = async (blob: Blob, name: string, mime: string) => {
    const url = await dataUrl(blob)
    return { ready: { name, mime, data: url.slice(url.indexOf(',') + 1) }, size: blob.size, url }
  }
  if (file.type.startsWith('image/') || ['heic', 'heif'].includes(extension)) {
    let photo: Blob
    try {
      photo = await shrink(file)
    } catch {
      throw new Error('No se puede leer esta imagen aquí. Guárdala como JPEG.')
    }
    const { url, ...rest } = await pack(photo, `${file.name.replace(/\.[^.]+$/, '') || 'imagen'}.jpg`, 'image/jpeg')
    return { ...rest, preview: url }
  }
  if (extension === 'pdf') {
    if (file.size > LIMITS.pdf_bytes) throw new Error(`Ocupa ${formatSize(file.size)}; un PDF puede llegar a ${formatSize(LIMITS.pdf_bytes)}.`)
    const { url: _, ...rest } = await pack(file, file.name, 'application/pdf')
    return rest
  }
  const mime = Object.hasOwn(TEXT_MIME, extension) ? TEXT_MIME[extension] : undefined
  if (mime) {
    if (file.size > LIMITS.text_bytes) throw new Error(`Ocupa ${formatSize(file.size)}; un texto puede llegar a ${formatSize(LIMITS.text_bytes)}.`)
    const { url: _, ...rest } = await pack(file, file.name, mime)
    return rest
  }
  throw new Error('Este tipo no se admite. Si es un documento, expórtalo a PDF.')
}

/** Los archivos del mensaje que se está escribiendo. */
export function createDraft() {
  let next = 1
  const draft = reactive({
    files: [] as DraftFile[],
    /** Por qué no se puede enviar todo junto, o `null`. */
    get problem(): string | null {
      const total = draft.files.reduce((sum, f) => sum + (f.ready ? f.size : 0), 0)
      return total > LIMITS.total_bytes ? `Entre todos ocupan ${formatSize(total)} y el máximo son ${formatSize(LIMITS.total_bytes)}: quita alguno.` : null
    },
    get sendable(): boolean {
      return !draft.problem && draft.files.every((f) => f.ready)
    },
    /** `false` si alguno se quedó fuera por ser ya demasiados. */
    async add(files: File[]): Promise<boolean> {
      const room = files.slice(0, Math.max(0, LIMITS.count - draft.files.length))
      const added = room.map((file) => {
        draft.files.push({ key: next++, name: file.name, size: file.size, ready: null })
        return { file, item: draft.files.at(-1)! }
      })
      // De una en una: varias fotos grandes a la vez llenan la memoria de un móvil.
      for (const { file, item } of added) {
        try {
          Object.assign(item, await prepare(file))
        } catch (e) {
          item.error = (e as Error).message
        }
      }
      return room.length === files.length
    },
    remove(keys: number[]): void {
      draft.files = draft.files.filter((f) => !keys.includes(f.key))
    },
  })
  return draft
}

// Leer los ya enviados. El gateway deja 2 descargas a la vez por persona: aquí van en cola y, si aun
// así están ocupadas (otro aparato), se reintenta.
const MAX_ACTIVE = 2
const MAX_CACHED = 40
const cache = new Map<string, Promise<Blob>>()
const waiting: Array<() => void> = []
let active = 0

async function download(id: string, messageId: string, index: number): Promise<Blob> {
  if (active >= MAX_ACTIVE) await new Promise<void>((resolve) => waiting.push(resolve))
  else active += 1
  try {
    for (let attempt = 1; ; attempt++) {
      try {
        return await getAttachment(id, messageId, index)
      } catch (e) {
        const busy = e instanceof ApiError && ['too_many_transfers', 'transfers_busy'].includes(e.message)
        if (!busy || attempt === 5) throw e
        await new Promise((resolve) => setTimeout(resolve, 1000 * attempt))
      }
    }
  } finally {
    const turn = waiting.shift() // hereda el hueco
    if (turn) turn()
    else active -= 1
  }
}

/** Los bytes de un archivo ya enviado; los últimos se guardan, así releer lo dicho no los pide otra vez. */
export function readAttachment(id: string, messageId: string, index: number): Promise<Blob> {
  const key = `${id}/${messageId}/${index}`
  let found = cache.get(key)
  if (!found) {
    found = download(id, messageId, index)
    cache.set(key, found)
    found.catch(() => cache.delete(key))
    if (cache.size > MAX_CACHED) cache.delete(cache.keys().next().value!)
  }
  return found
}

export const attachmentUrl = async (id: string, messageId: string, index: number) => dataUrl(await readAttachment(id, messageId, index))
