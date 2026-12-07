<script setup lang="ts">
// Un bloque de una superficie (`fogar.ui` v1), en nativo y nunca como HTML. Opciones y aprobaciones se
// contestan una vez (`answer`); lo contestado (`answers`, del gateway) sale marcado y desactivado. Ids y
// `value` nunca se enseñan.
import { computed, ref } from 'vue'
import type { UiAnswer, UiBlock } from '../lib/ui'
import MarkdownUi from './MarkdownUi'

const props = defineProps<{
  block: UiBlock
  answers?: Record<string, string[]>
  /** No se puede contestar ahora (sin conexión, u otra respuesta en marcha). */
  disabled?: boolean
}>()
const emit = defineEmits<{ answer: [blockId: string, answer: UiAnswer] }>()

const STEP_LABEL = { pending: 'Pendiente', in_progress: 'En curso', completed: 'Hecho' } as const
const DECISION = { approve: 'Aprobado', reject: 'Rechazado' } as const
const hechos = computed(() =>
  props.block.type === 'steps' ? props.block.items.filter((s) => s.status === 'completed').length : 0,
)
const elegido = computed(() => props.answers?.[props.block.id] ?? null)
const bloqueado = computed(() => !!props.disabled || !!elegido.value)
// Las marcadas de un `options` con `multiSelect`, hasta pulsar «Enviar».
const marcadas = ref<string[]>([])
const resumen = computed(() => {
  const b = props.block
  const e = elegido.value
  if (!e) return null
  if (b.type === 'approval') return DECISION[e[0] as keyof typeof DECISION] ?? null
  if (b.type === 'options') return b.options.filter((o) => e.includes(o.value)).map((o) => o.label).join(', ')
  return null
})
</script>

<template>
  <MarkdownUi v-if="block.type === 'markdown'" :text="block.text" />

  <fieldset v-else-if="block.type === 'options' && block.multiSelect" class="opciones" :disabled="bloqueado">
    <legend>{{ block.prompt }}</legend>
    <label v-for="o in block.options" :key="o.value" class="opcion">
      <input
        type="checkbox"
        :checked="(elegido ?? marcadas).includes(o.value)"
        @change="marcadas = marcadas.includes(o.value) ? marcadas.filter((v) => v !== o.value) : [...marcadas, o.value]"
      />
      {{ o.label }}
    </label>
    <button
      v-if="!elegido"
      type="button"
      :disabled="!marcadas.length"
      @click="emit('answer', block.id, { values: block.options.map((o) => o.value).filter((v) => marcadas.includes(v)) })"
    >
      Enviar
    </button>
    <p v-if="resumen" class="resumen fg-meta">Contestado: {{ resumen }}</p>
  </fieldset>

  <fieldset v-else-if="block.type === 'options'" class="opciones" :disabled="bloqueado">
    <legend>{{ block.prompt }}</legend>
    <button
      v-for="o in block.options"
      :key="o.value"
      type="button"
      class="opcion"
      :class="{ elegida: elegido?.includes(o.value) }"
      :aria-pressed="elegido ? elegido.includes(o.value) : undefined"
      @click="emit('answer', block.id, { values: [o.value] })"
    >
      {{ o.label }}
    </button>
    <p v-if="resumen" class="resumen fg-meta">Contestado: {{ resumen }}</p>
  </fieldset>

  <fieldset v-else-if="block.type === 'approval'" class="aprobacion" :disabled="bloqueado">
    <legend>{{ block.title }}</legend>
    <p v-if="block.detail" class="detalle">{{ block.detail }}</p>
    <div v-if="!elegido" class="acciones">
      <button type="button" @click="emit('answer', block.id, { decision: 'approve' })">Aprobar</button>
      <button type="button" @click="emit('answer', block.id, { decision: 'reject' })">Rechazar</button>
    </div>
    <p v-if="resumen" class="resumen fg-meta">{{ resumen }}</p>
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
    <BloqueUi
      v-if="block.child"
      :block="block.child"
      :answers="answers"
      :disabled="disabled"
      @answer="(id, a) => emit('answer', id, a)"
    />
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
button {
  min-height: 40px;
  padding: 8px 16px;
  border: 0;
  border-radius: 20px;
  background: var(--piedra-alta);
  color: var(--hueso);
  font: inherit;
  box-shadow: inset 0 0 0 1px var(--veta);
  cursor: pointer;
}
button:hover:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--hueso-tenue);
}
button:focus-visible {
  outline: 2px solid var(--hueso);
  outline-offset: 2px;
}
button:disabled {
  cursor: default;
  opacity: 0.55;
}
button.elegida {
  opacity: 1;
  box-shadow: inset 0 0 0 2px var(--llama);
}
label.opcion {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 40px;
}
.resumen {
  width: 100%;
  margin: 0;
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
