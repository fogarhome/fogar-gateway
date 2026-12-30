<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useTemplateRef } from 'vue'
import { ApiError } from '@/api/http'
import type { Conversation } from '@/api/types'
import { deleteErrorText } from '@/lib/conversations'
import { toast } from '@/lib/toasts'
import { useConversationsStore } from '@/stores/conversations'
import { useSessionStore } from '@/stores/session'
import FgBoton from './FgBoton.vue'
import FgConfirmar from './FgConfirmar.vue'
import FgIcono from './FgIcono.vue'

// El «⋯» de una conversación, en su fila y en su cabecera: archivar y eliminar. `actua` sale al
// elegir (la fila puede irse y este componente con ella); `archivada`, cuando ya lo está. Los textos, los de la app de escritorio.
const props = defineProps<{ conversacion: Conversation; titulo: string }>()
const emit = defineEmits<{ actua: [accion: 'archivar' | 'eliminar']; archivada: [] }>()
const conversations = useConversationsStore()
const session = useSessionStore()

const casa = computed(() => !props.conversacion.owner_user_id)
const puedeEliminar = computed(() => !casa.value || session.can('chat.delete'))
// A medias, solo se puede volver a intentar; mientras lo hace este navegador, nada.
const puedeArchivar = computed(() => !props.conversacion.deleting)
const visible = computed(() => !conversations.removing.has(props.conversacion.id) && (puedeArchivar.value || puedeEliminar.value))

const raiz = useTemplateRef<HTMLElement>('raiz')
const menu = useTemplateRef<HTMLElement>('menu')
const abierto = ref(false)
const confirmando = ref(false)
const sitio = ref({})
const boton = () => raiz.value?.querySelector('button')

async function abrir(e: MouseEvent): Promise<void> {
  abierto.value = true
  await nextTick()
  const m = menu.value
  const r = boton()?.getBoundingClientRect()
  if (!m || !r) return
  // Un clic derecho en la fila llega fuera del botón: el menú sale en el puntero. Con teclado no hay puntero.
  const puntero = !e.isTrusted && (e.clientX > 0 || e.clientY > 0)
  const x = puntero ? e.clientX : r.right - m.offsetWidth
  const y = puntero ? e.clientY : r.bottom + 4
  const arriba = y + m.offsetHeight + 8 > window.innerHeight
  sitio.value = {
    transformOrigin: `${puntero ? 'left' : 'right'} ${arriba ? 'bottom' : 'top'}`,
    left: `${Math.max(8, Math.min(x, window.innerWidth - m.offsetWidth - 8))}px`,
    top: `${Math.max(8, Math.min(y, window.innerHeight - m.offsetHeight - 8))}px`,
  }
  m.querySelector('button')?.focus({ preventScroll: true })
  window.addEventListener('scroll', cerrar, { capture: true, passive: true })
}
function soltar(): void {
  abierto.value = false
  window.removeEventListener('scroll', cerrar, { capture: true })
}
onBeforeUnmount(soltar)
function cerrar(): void {
  soltar()
  boton()?.focus({ preventScroll: true })
}
function alTeclear(e: KeyboardEvent): void {
  if (e.key === 'Escape' || e.key === 'Tab') {
    e.preventDefault()
    return cerrar()
  }
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  e.preventDefault()
  const opciones = [...(menu.value?.querySelectorAll('button') ?? [])]
  const i = opciones.indexOf(document.activeElement as HTMLButtonElement)
  opciones.at((i + (e.key === 'ArrowDown' ? 1 : -1)) % opciones.length)?.focus()
}

async function archivar(id: string, valor: boolean): Promise<void> {
  try {
    await conversations.setArchived(id, valor)
    if (valor) emit('archivada')
    toast('ok', valor ? 'Archivada' : 'De vuelta en la lista', undefined, { label: 'Deshacer', run: () => void archivar(id, !valor) })
  } catch (e) {
    const ida = e instanceof ApiError && e.status === 404
    toast('bad', valor ? 'No se ha podido archivar' : 'No se ha podido desarchivar', ida ? 'Esa conversación ya no existe.' : 'Prueba otra vez.')
  }
}
function alArchivar(): void {
  cerrar()
  void archivar(props.conversacion.id, !props.conversacion.archived)
  emit('actua', 'archivar')
}
function preguntar(): void {
  cerrar()
  confirmando.value = true
}
async function eliminar(): Promise<void> {
  const { titulo, conversacion } = props
  confirmando.value = false
  const aMedias = conversacion.deleting
  const fin = conversations.remove(conversacion.id)
  emit('actua', 'eliminar')
  try {
    await fin
    toast('ok', 'Eliminada')
  } catch (e) {
    const { title, body } = deleteErrorText(e, titulo, aMedias)
    toast('bad', title, body)
  }
}
</script>

<template>
  <span ref="raiz">
    <FgBoton
      v-if="visible"
      icono="puntos"
      solo-icono
      class="puntos"
      :aria-label="`Más acciones: ${titulo}`"
      title="Más acciones"
      aria-haspopup="menu"
      :aria-expanded="abierto"
      @click="abrir"
    />
    <Teleport to="body">
      <div v-if="abierto" class="fondo" @click="cerrar" @contextmenu.prevent="cerrar" />
      <div v-if="abierto" ref="menu" class="menu" role="menu" :aria-label="titulo" :style="sitio" @keydown="alTeclear">
        <button v-if="puedeArchivar" type="button" role="menuitem" data-testid="archivar" @click="alArchivar">
          <FgIcono :nombre="conversacion.archived ? 'desarchivar' : 'archivar'" />{{ conversacion.archived ? 'Desarchivar' : 'Archivar' }}{{ casa ? ' para toda la casa' : '' }}
        </button>
        <button v-if="puedeEliminar" type="button" role="menuitem" class="mal" data-testid="eliminar" @click="preguntar">
          <FgIcono nombre="eliminar" />Eliminar…
        </button>
      </div>
      <FgConfirmar v-if="confirmando" :titulo="`¿Eliminar «${titulo}»?`" aceptar="Eliminar" @cancelar="confirmando = false" @aceptar="eliminar">
        Se borran sus mensajes en Fogar y en OpenClaw, y no se puede recuperar.<template v-if="casa"> Es de la casa: deja de estar para todos.</template>
        Si Fogar está contestando, se para. Lo que ya haya apuntado en su memoria no se borra.
        Los archivos enviados pueden quedar guardados en OpenClaw.
      </FgConfirmar>
    </Teleport>
  </span>
</template>

<style scoped>
.puntos:not(:hover, [aria-expanded='true']) {
  background: none;
}
.fondo {
  position: fixed;
  inset: 0;
  z-index: 29;
}
.menu {
  position: fixed;
  z-index: 30;
  min-width: 220px;
  max-width: calc(100vw - 16px);
  padding: 6px;
  border-radius: var(--radio-bloque);
  background: var(--piedra-alta);
  box-shadow: var(--sombra-vidrio);
  transform-origin: top right;
  transition:
    opacity 140ms var(--ease-out),
    transform 140ms var(--ease-out);
}
@starting-style {
  .menu {
    opacity: 0;
    transform: scale(0.96);
  }
}
.menu button {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 44px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radio-chip);
  background: none;
  text-align: left;
  cursor: pointer;
}
.menu button:hover,
.menu button:focus-visible {
  background: var(--velo);
}
.menu button:focus-visible {
  outline-offset: -2px;
}
.menu .mal {
  color: var(--error);
}
</style>
