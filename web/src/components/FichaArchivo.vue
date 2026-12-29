<script setup lang="ts">
import FgEstado from './FgEstado.vue'
import FgIcono from './FgIcono.vue'

// Un archivo en una línea: miniatura u hoja, nombre y tamaño (o qué le pasa).
defineProps<{ nombre: string; detalle: string; miniatura?: string; error?: boolean }>()
</script>

<template>
  <div class="ficha">
    <img v-if="miniatura" :src="miniatura" alt="" />
    <FgIcono v-else nombre="hoja" />
    <div class="datos">
      <p class="nombre" :title="nombre">{{ nombre }}</p>
      <FgEstado v-if="error" tono="bad" :texto="detalle" :tam="12" class="fg-meta" />
      <p v-else class="fg-meta">{{ detalle }}</p>
    </div>
    <slot />
  </div>
</template>

<style scoped>
.ficha {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: min(280px, 100%);
  min-height: 56px;
  padding: 6px 6px 6px 10px;
  border-radius: var(--radio-nodo);
  background: var(--velo);
  text-align: left;
}
.ficha > :deep(svg) {
  flex: none;
}
img {
  flex: none;
  width: 44px;
  height: 44px;
  object-fit: cover;
  border-radius: 8px;
}
.datos {
  flex: 1;
  min-width: 0;
  padding-right: 6px;
}
.nombre {
  margin: 0;
  overflow: hidden;
  font-size: 14px;
  font-weight: 550;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.datos > p.fg-meta {
  color: var(--hueso-suave); /* el tenue no llega a 4,5:1 sobre un mensaje propio */
}
</style>
