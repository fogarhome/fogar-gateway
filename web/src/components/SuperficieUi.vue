<script setup lang="ts">
// Una superficie del agente (`fogar.ui` v1, docs/client-protocol.md §20). Si llega sin bloques (el
// gateway la degradó), se enseña su `text` tal cual: texto plano, nunca markdown.
import type { UiSurface } from '../lib/ui'
import BloqueUi from './BloqueUi.vue'

defineProps<{ surface: UiSurface }>()
</script>

<template>
  <div class="superficie">
    <template v-if="surface.blocks.length">
      <BloqueUi v-for="b in surface.blocks" :key="b.id" :block="b" />
    </template>
    <p v-else class="texto">{{ surface.text }}</p>
  </div>
</template>

<style scoped>
.superficie {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.texto {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
