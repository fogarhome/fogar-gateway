<script setup lang="ts">
import { onBeforeUnmount, onMounted, reactive, ref, useTemplateRef } from 'vue'
import type { Attachment } from '@/api/types'
import { attachmentUrl, formatSize, readAttachment } from '@/lib/attachments'
import { toast } from '@/lib/toasts'
import FgBoton from './FgBoton.vue'
import FichaArchivo from './FichaArchivo.vue'

// Los archivos de un mensaje: las fotos se ven (y se amplían); lo demás se descarga, y el que no se
// puede ver dice por qué. Se piden al acercarse a la pantalla: una conversación larga puede llevar muchas.
const props = defineProps<{ conversacion: string; mensaje: string; adjuntos: Attachment[] }>()

const urls = reactive<Record<number, string>>({})
const fallidas = reactive(new Set<number>())
type Guardado = Attachment & { index: number }
const guardado = (a: Attachment): a is Guardado => a.index !== null && !a.error
const NO_LLEGO = 'El archivo no ha llegado. Pídeselo otra vez.'
const PEGAS: Record<string, string> = {
  attachment_pending: 'El archivo todavía no ha llegado. Vuelve a abrir la conversación en unos segundos.',
  attachment_too_large: 'Solo se abren archivos de hasta 6 MB. Si lo hizo Fogar, pídele uno más pequeño.',
  attachment_not_allowed: 'OpenClaw no permite este archivo. Puedes probar a pedírselo a Fogar en otro formato.',
}
const esImagen = (a: Guardado) => ['image/jpeg', 'image/png', 'image/webp'].includes(a.mime)

const raiz = useTemplateRef<HTMLElement>('raiz')
let observador: IntersectionObserver | undefined
function cargar(): void {
  observador?.disconnect()
  props.adjuntos.filter(guardado).filter(esImagen).forEach(pedir)
}
function pedir(a: Guardado): void {
  fallidas.delete(a.index)
  attachmentUrl(props.conversacion, props.mensaje, a.index).then(
    (url) => (urls[a.index] = url),
    () => fallidas.add(a.index),
  )
}
onMounted(() => {
  if (!props.adjuntos.filter(guardado).some(esImagen)) return
  if (typeof IntersectionObserver === 'undefined') return cargar()
  observador = new IntersectionObserver((vistas) => vistas.some((v) => v.isIntersecting) && cargar(), { rootMargin: '600px' })
  observador.observe(raiz.value!)
})
onBeforeUnmount(() => observador?.disconnect())

const visor = useTemplateRef<HTMLDialogElement>('visor')
const ampliada = ref<Guardado | null>(null)
function ampliar(a: Guardado): void {
  ampliada.value = a
  visor.value?.showModal()
}

const bajando = ref<number | null>(null)
async function descargar(a: Guardado): Promise<void> {
  if (bajando.value !== null) return
  bajando.value = a.index
  try {
    const url = URL.createObjectURL(await readAttachment(props.conversacion, props.mensaje, a.index))
    Object.assign(document.createElement('a'), { href: url, download: a.name }).click()
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  } catch {
    toast('bad', `No se ha podido descargar «${a.name}»`, 'Puede que OpenClaw ya no lo guarde o que ahora no responda.')
  } finally {
    bajando.value = null
  }
}
</script>

<template>
  <div ref="raiz" class="adjuntos">
    <template v-for="(a, i) in adjuntos" :key="i">
      <FichaArchivo v-if="!guardado(a)" :nombre="a.name" :detalle="PEGAS[a.error ?? ''] ?? NO_LLEGO" :error="a.error !== 'attachment_pending'" />
      <button v-else-if="esImagen(a) && !fallidas.has(a.index)" type="button" class="foto" :disabled="!urls[a.index]" :aria-label="`Ampliar ${a.name}`" @click="ampliar(a)">
        <img v-if="urls[a.index]" :src="urls[a.index]" :width="a.width" :height="a.height" :alt="a.name" />
        <!-- Ocupa ya su sitio: al llegar la foto no se mueve nada. -->
        <svg v-else class="hueco" :width="a.width || 280" :height="a.height || 210" :viewBox="`0 0 ${a.width || 280} ${a.height || 210}`" aria-hidden="true" />
      </button>
      <button v-else-if="esImagen(a)" type="button" class="archivo" :aria-label="`Volver a cargar ${a.name}`" @click="pedir(a)">
        <FichaArchivo :nombre="a.name" detalle="No se ha podido cargar. Pulsa para reintentar." />
      </button>
      <button v-else type="button" class="archivo" :aria-label="`Descargar ${a.name}`" :aria-busy="bajando === a.index" @click="descargar(a)">
        <FichaArchivo :nombre="a.name" :detalle="bajando === a.index ? 'Descargando…' : a.size ? formatSize(a.size) : 'Archivo'" />
      </button>
    </template>
    <dialog ref="visor" class="visor" :aria-label="ampliada?.name" @click="visor?.close()">
      <img v-if="ampliada" :src="urls[ampliada.index]" :alt="ampliada.name" />
      <FgBoton icono="cerrar" solo-icono class="cerrar" title="Cerrar" aria-label="Cerrar" />
    </dialog>
  </div>
</template>

<style scoped>
.adjuntos {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  margin: 6px 0;
}
.foto,
.archivo {
  max-width: 100%;
  padding: 0;
  border: 0;
  border-radius: var(--radio-nodo);
  background: none;
  cursor: pointer;
}
.foto {
  cursor: zoom-in;
}
.foto:disabled {
  cursor: default;
}
.foto > * {
  display: block;
  width: auto;
  max-width: min(280px, 100%);
  height: auto;
  min-width: 44px;
  max-height: 220px;
  min-height: 44px;
  object-fit: cover; /* una muy alargada no se queda en una raya; ampliada se ve entera */
  border-radius: var(--radio-nodo);
}
.hueco {
  background: var(--velo);
}
@media (hover: hover) {
  .archivo:hover {
    background: var(--velo);
  }
}
.visor {
  max-width: 100vw;
  max-height: 100dvh;
  padding: 0;
  border: 0;
  background: none;
  cursor: zoom-out;
}
.visor::backdrop {
  background: rgb(0 0 0 / 0.85);
}
.visor,
.visor::backdrop {
  opacity: 0;
  transition:
    opacity 160ms var(--ease-out),
    display 160ms allow-discrete,
    overlay 160ms allow-discrete;
}
.visor[open],
.visor[open]::backdrop {
  opacity: 1;
}
@starting-style {
  .visor[open],
  .visor[open]::backdrop {
    opacity: 0;
  }
  .visor[open] img {
    transform: scale(0.97);
  }
}
.visor img {
  transition: transform 160ms var(--ease-out);
  display: block;
  max-width: 100vw;
  max-height: 100dvh;
}
.cerrar {
  position: fixed;
  top: 16px;
  right: 16px;
  background: var(--piedra-alta);
}
</style>
