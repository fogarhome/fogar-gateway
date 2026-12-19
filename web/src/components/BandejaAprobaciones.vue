<script setup lang="ts">
// The approvals inbox (docs/client-protocol.md §20): a counter, only while something waits for an
// answer, that opens a floating panel with the cards of every conversation. Same card and rules as the
// chat: text only, high risk for an admin, expiry. `donde`: the sidebar and the mobile header each
// render one (only one is visible), so their ids must differ.
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { isOpen } from '@/lib/approvals'
import { useApprovalsStore } from '@/stores/approvals'
import { useEventsStore } from '@/stores/events'
import ApprovalCard from './ApprovalCard.vue'

const props = defineProps<{ donde: string }>()
const store = useApprovalsStore()
const events = useEventsStore()
const route = useRoute()

const segundo = ref(Date.now())
// Waiting for an answer, the one that expires first on top.
const enEspera = computed(() =>
  store.board.items.filter((a) => isOpen(a, segundo.value)).sort((x, y) => x.expiresAt - y.expiresAt),
)
const n = computed(() => enEspera.value.length)
const abierto = ref(false)
const boton = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const panelId = computed(() => `bandeja-${props.donde}`)

// A one-second clock only while one is still in time: a lost `approval_resolved` does not keep it alive.
let tic: ReturnType<typeof setInterval> | undefined
watch(
  () => n.value > 0,
  (si) => {
    clearInterval(tic)
    tic = undefined
    if (si) {
      segundo.value = Date.now()
      tic = setInterval(() => (segundo.value = Date.now()), 1000)
    }
  },
  { immediate: true },
)
// The answered card leaves the panel: focus stays in the panel (which says so when nothing is left).
watch(n, async () => {
  if (!abierto.value) return
  await nextTick()
  if (!panel.value?.contains(document.activeElement)) panel.value?.focus()
})
watch(() => route.fullPath, () => (abierto.value = false))

// A new request is announced here unless its conversation is open: there the chat already says it.
// Decided when it arrives, so changing page does not read an old one again.
const aviso = ref('')
const announceHigh = ref(false)
watch(
  () => store.board.announced,
  () => {
    const ultima = store.board.items.at(-1)
    aviso.value = ultima && ultima.conversation !== route.params.id ? store.board.announcement : ''
    announceHigh.value = store.board.announcedHigh // not the last item: a load can add several
  },
)

function cerrar(devolverFoco = true): void {
  abierto.value = false
  if (devolverFoco) boton.value?.focus()
}
async function alternar(): Promise<void> {
  abierto.value = !abierto.value
  if (abierto.value) {
    events.ensure() // a 401/403 stopped the stream for good: opening the panel is the retry
    await nextTick()
    panel.value?.focus()
  }
}
function fuera(e: PointerEvent): void {
  const t = e.target as Node
  if (!panel.value?.contains(t) && !boton.value?.contains(t)) cerrar(false)
}
watch(abierto, (si) => (si ? document.addEventListener('pointerdown', fuera) : document.removeEventListener('pointerdown', fuera)))
onBeforeUnmount(() => {
  clearInterval(tic)
  document.removeEventListener('pointerdown', fuera)
})
</script>

<template>
  <div class="bandeja" :class="{ vacia: !n && !abierto }">
    <!-- Only a high-risk request interrupts the screen reader; a normal one waits its turn. -->
    <span class="fg-solo-lector" aria-live="assertive"><span :key="store.board.announced">{{ announceHigh ? aviso : '' }}</span></span>
    <span class="fg-solo-lector" aria-live="polite"><span :key="store.board.announced">{{ announceHigh ? '' : aviso }}</span></span>
    <button
      v-if="n || abierto"
      ref="boton"
      type="button"
      class="contador"
      :aria-expanded="abierto"
      :aria-controls="panelId"
      @click="alternar"
    >
      <span class="numero">{{ n }}</span> {{ n === 1 ? 'permiso pendiente' : 'permisos pendientes' }}
    </button>
    <section
      v-if="abierto"
      :id="panelId"
      ref="panel"
      class="panel"
      tabindex="-1"
      aria-label="Fogar pide permiso"
      @keydown.esc.stop="cerrar()"
    >
      <div v-for="a in enEspera" :key="a.id" class="item">
        <ApprovalCard :approval="a" :now="segundo" :id-prefix="panelId" @answer="(d) => store.answer(a.id, d)" />
        <RouterLink :to="`/conversaciones/${encodeURIComponent(a.conversation)}`" class="abrir">Abrir conversación</RouterLink>
      </div>
      <p v-if="!n" class="nada fg-meta">No queda nada pendiente.</p>
    </section>
  </div>
</template>

<style scoped>
.bandeja {
  position: relative;
}
/* Nothing to show: it takes no room, so the sidebar does not move when the counter appears. */
.bandeja.vacia {
  display: contents;
}
.nada {
  margin: 0;
  padding: 4px 2px;
}
.contador {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  padding: 0 14px;
  border: 0;
  border-radius: 999px;
  background: var(--velo);
  color: var(--hueso);
  font: inherit;
  font-size: 14px;
  font-weight: 550;
  cursor: pointer;
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--contra) 55%, transparent);
}
.contador:hover {
  background: var(--velo-alto);
}
.numero {
  font-variant-numeric: tabular-nums;
  font-weight: 650;
}
.panel {
  position: absolute;
  top: calc(100% + 8px);
  left: 0;
  z-index: 30;
  width: min(440px, calc(100vw - 32px));
  max-height: min(70vh, 640px);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px;
  border-radius: var(--radio-bloque);
  background: var(--noche);
  box-shadow:
    inset 0 0 0 1px var(--veta),
    0 16px 40px rgb(0 0 0 / 45%);
  transform-origin: top left;
  animation: aparece 160ms cubic-bezier(0.23, 1, 0.32, 1);
}
.panel:focus {
  outline: none;
}
.panel:focus-visible {
  outline: 2px solid var(--contra);
}
.item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.abrir {
  align-self: flex-start;
  padding: 4px 2px;
  font-size: 14px;
  color: var(--hueso-suave);
}
.abrir:hover {
  color: var(--hueso);
}
@keyframes aparece {
  from {
    opacity: 0;
    transform: translateY(-4px) scale(0.98);
  }
}
@media (prefers-reduced-motion: reduce) {
  .panel {
    animation: none;
  }
}
@media (max-width: 760px) {
  .bandeja {
    position: static;
  }
  .panel {
    position: fixed;
    top: 64px;
    left: 16px;
    right: 16px;
    width: auto;
    transform-origin: top right;
  }
}
</style>
