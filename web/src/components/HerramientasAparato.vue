<script setup lang="ts">
import type { DeviceTools } from '@/api/types'
import FgEstado from './FgEstado.vue'

// Lo que el aparato ofrece al agente (#480), solo lectura: su familia, sus herramientas y si está
// conectado (tiene /events abierto). Las que piden confirmación el gateway nunca las ofrece.
defineProps<{ tools: DeviceTools }>()
</script>

<template>
  <section class="herramientas" aria-labelledby="h-herramientas">
    <h2 id="h-herramientas" class="fg-h2">Herramientas para el agente</h2>
    <p class="fg-meta cab">
      Familia <b>{{ tools.family }}</b>
      <FgEstado :tono="tools.online ? 'ok' : 'off'" :texto="tools.online ? 'Conectada' : 'Desconectada'" />
    </p>
    <ul class="lista">
      <li v-for="t in tools.tools" :key="t.name">
        <code>{{ t.name }}</code>
        <span v-if="t.confirm" class="fg-meta">pide confirmación: Fogar no la ofrece al agente</span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.herramientas {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-top: 1px solid var(--veta);
  padding-top: 22px;
}
.cab {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  margin: 0;
}
.lista {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.lista li {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 4px 12px;
  border-radius: var(--radio-nodo);
  background: var(--piedra);
}
</style>
