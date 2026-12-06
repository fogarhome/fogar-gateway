<script setup lang="ts">
// Un bloque de una superficie (`fogar.ui` v1), en nativo y nunca como HTML. Solo lectura: los botones
// de opciones y aprobaciones aún no hacen nada (llegan con `ui_action`, fase C). Ids y `value` nunca
// se enseñan.
import { computed } from 'vue'
import type { UiBlock } from '../lib/ui'
import MarkdownUi from './MarkdownUi'

const props = defineProps<{ block: UiBlock }>()

const STEP_LABEL = { pending: 'Pendiente', in_progress: 'En curso', completed: 'Hecho' } as const
const hechos = computed(() =>
  props.block.type === 'steps' ? props.block.items.filter((s) => s.status === 'completed').length : 0,
)
</script>

<template>
  <MarkdownUi v-if="block.type === 'markdown'" :text="block.text" />

  <fieldset v-else-if="block.type === 'options'" class="opciones" disabled>
    <legend>{{ block.prompt }}</legend>
    <button v-for="o in block.options" :key="o.value" type="button" class="opcion">{{ o.label }}</button>
  </fieldset>

  <fieldset v-else-if="block.type === 'approval'" class="aprobacion" disabled>
    <legend>{{ block.title }}</legend>
    <p v-if="block.detail" class="detalle">{{ block.detail }}</p>
    <div class="acciones">
      <button type="button">Aprobar</button>
      <button type="button">Rechazar</button>
    </div>
  </fieldset>

  <section v-else-if="block.type === 'steps'" class="pasos">
    <p class="cab fg-meta">
      <span v-if="block.title">{{ block.title }} · </span>{{ hechos }}/{{ block.items.length }}
    </p>
    <ol>
      <li v-for="(s, i) in block.items" :key="i" :class="s.status">
        <span class="fg-solo-lector">{{ STEP_LABEL[s.status] }}: </span>{{ s.label }}
      </li>
    </ol>
  </section>

  <section v-else-if="block.type === 'card'" class="tarjeta" :class="block.tone ?? 'neutral'">
    <h3>{{ block.title }}</h3>
    <BloqueUi v-if="block.child" :block="block.child" />
  </section>
</template>

<style scoped>
.opciones,
.aprobacion {
  margin: 0;
  padding: 0;
  border: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
legend {
  margin-bottom: 8px;
  padding: 0;
}
.acciones {
  display: flex;
  gap: 8px;
}
.detalle {
  margin: 0;
  width: 100%;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.pasos ol {
  margin: 4px 0 0;
  padding-left: 1.4em;
}
.pasos .completed {
  color: var(--hueso-suave);
  text-decoration: line-through;
}
.pasos .in_progress {
  font-weight: 550;
}
.cab {
  margin: 0;
}
.tarjeta {
  padding: 12px 16px;
  border-radius: var(--radio-bloque);
  background: var(--piedra-alta);
  border-left: 3px solid var(--hueso-suave);
}
.tarjeta.warning,
.tarjeta.danger {
  border-left-color: var(--degradado);
}
.tarjeta.success,
.tarjeta.info {
  border-left-color: var(--llama);
}
h3 {
  margin: 0 0 6px;
  font-size: 16px;
}
:deep(.markdown p) {
  margin: 0 0 8px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
:deep(.markdown .host) {
  font-size: 12px;
}
</style>
