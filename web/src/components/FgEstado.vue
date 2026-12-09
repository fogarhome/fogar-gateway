<script lang="ts">
// Estado del panel (docs/ui/status-marks.md, elegido el 9 dic de 2026): lo que va bien no se dibuja, lo raro
// lo dice la frase, y solo el fallo lleva marca: el arco roto del hogar, en --error. La forma distingue el
// fallo, nunca el color solo. ok → la frase tal cual (o solo para el lector, con `callado`) · warn → la
// frase en hueso · off → la frase tenue · bad → arco roto + la frase en --error.
export type EstadoTono = 'ok' | 'warn' | 'bad' | 'off'
</script>

<script setup lang="ts">
defineProps<{
  tono: EstadoTono
  texto?: string
  tam?: number
  /** Reserva el hueco de la marca aunque no la haya, para que las filas de una lista no se muevan. */
  hueco?: boolean
  /** Lo normal callado: la frase solo para el lector de pantalla (listas densas). */
  callado?: boolean
}>()
</script>

<template>
  <span class="estado" :class="[tono, { callado: callado && tono === 'ok' }]">
    <svg v-if="tono === 'bad'" :width="tam ?? 14" :height="tam ?? 14" viewBox="0 0 16 16" fill="none" stroke="currentColor"
      :stroke-width="(tam ?? 14) <= 12 ? 1.75 : 1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
      <path d="M2.6 13.4V8.6a5.4 5.4 0 0 1 4.1-5.25" />
      <path d="M9.7 5.2l3.7 8.2" />
      <path d="M1.1 13.4h13.8" />
    </svg>
    <span v-else-if="hueco" class="hueco" :style="{ width: `${tam ?? 14}px` }" aria-hidden="true" />
    <span v-if="texto" class="frase" :class="{ 'fg-solo-lector': callado && tono === 'ok' }">{{ texto }}</span><slot />
  </span>
</template>

<style scoped>
.estado {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.estado.callado {
  gap: 0;
}
svg,
.hueco {
  flex: none;
}
.bad svg,
.bad .frase {
  color: var(--error);
}
.bad .frase {
  font-weight: 550;
}
.warn .frase {
  color: var(--hueso);
}
.off .frase {
  color: var(--hueso-tenue);
}
</style>
