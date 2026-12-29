<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'
import { dismissToast, toasts } from '@/lib/toasts'
import FgBoton from './FgBoton.vue'
import FgEstado from './FgEstado.vue'
import FgIcono from './FgIcono.vue'

// Avisos breves (copiado, guardado, error al guardar). Se van solos a los 5 s; los de error se quedan
// hasta cerrarlos. Se anuncian por una región viva educada. Solo el de error lleva marca (el arco roto) y un
// filete: lo normal no se dibuja (docs/ui/status-marks.md).
const timers = new Map<number, ReturnType<typeof setTimeout>>()

// Con el puntero o el foco en un aviso, espera: puede estar yendo a «Deshacer».
function irse(id: number): void {
  if (document.querySelector('.aviso:hover, .aviso:focus-within')) timers.set(id, setTimeout(irse, 1000, id))
  else {
    timers.delete(id)
    dismissToast(id)
  }
}

watch(
  () => toasts.map((t) => t.id),
  () => {
    for (const t of toasts) {
      if (t.tone !== 'bad' && !timers.has(t.id)) timers.set(t.id, setTimeout(irse, 5000, t.id))
    }
  },
  { immediate: true },
)
onBeforeUnmount(() => timers.forEach(clearTimeout))
</script>

<template>
  <div class="avisos" role="status" aria-live="polite">
    <TransitionGroup name="aviso">
      <div v-for="t in toasts" :key="t.id" class="aviso" :class="{ bad: t.tone === 'bad' }">
        <FgEstado v-if="t.tone === 'bad'" tono="bad" />
        <div class="texto">
          <p class="titulo">{{ t.title }}</p>
          <p v-if="t.body" class="cuerpo">{{ t.body }}</p>
        </div>
        <FgBoton v-if="t.action" tam="sm" class="accion" @click="(t.action.run(), dismissToast(t.id))">{{ t.action.label }}</FgBoton>
        <button type="button" class="cerrar" aria-label="Cerrar aviso" @click="dismissToast(t.id)">
          <FgIcono nombre="cerrar" :tam="16" />
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.avisos {
  position: fixed;
  right: 16px;
  bottom: 16px;
  z-index: 20;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: min(380px, calc(100vw - 32px));
  pointer-events: none;
}
@media (max-width: 760px) {
  .avisos {
    bottom: calc(77px + env(safe-area-inset-bottom)); /* encima de la barra de abajo */
  }
}
/* En un chat, abajo está la caja de escribir. */
:global(body:has(.redactar) .avisos) {
  top: 20px;
  bottom: auto;
}
@media (max-width: 760px) {
  :global(body:has(.redactar) .avisos) {
    top: 72px;
  }
}
.aviso {
  pointer-events: auto;
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: start;
  gap: 10px;
  padding: 12px 8px 12px 14px;
  border-radius: var(--radio-nodo);
  background: var(--piedra-alta);
  box-shadow: inset 0 0 0 1px var(--veta), 0 18px 40px -20px rgb(0 0 0 / 0.7);
}
.aviso:not(.bad) {
  grid-template-columns: 1fr auto;
}
.aviso.bad {
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--error) 55%, transparent), 0 18px 40px -20px rgb(0 0 0 / 0.7);
}
.aviso :deep(.estado) {
  padding-top: 3px;
}
.titulo {
  margin: 0;
  font-weight: 550;
}
.cuerpo {
  margin: 2px 0 0;
  font-size: 14px;
  color: var(--hueso-suave);
}
.aviso:not(.bad):has(.accion) {
  grid-template-columns: 1fr auto auto;
  align-items: center;
}
.cerrar {
  width: 32px;
  height: 32px;
  border: 0;
  border-radius: 999px;
  background: none;
  color: var(--hueso-suave);
  display: grid;
  place-items: center;
  cursor: pointer;
}
.cerrar:hover {
  background: var(--velo);
  color: var(--hueso);
}
.aviso-enter-active,
.aviso-leave-active {
  transition:
    opacity var(--t-base) var(--ease-out),
    transform var(--t-base) var(--ease-out);
}
.aviso-enter-from,
.aviso-leave-to {
  opacity: 0;
  transform: translateY(6px);
}
</style>
