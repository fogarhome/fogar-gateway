<script setup lang="ts">
import { computed, useId } from 'vue'

// Qué agentes puede usar una persona: todos, o solo los marcados y cuál de ellos la atiende. Sin
// elegir (`undefined`) no hay nada marcado: quien da de alta decide, nunca queda en «todos» sin querer.
const agentes = defineModel<string[] | null | undefined>('agentes', { required: true })
const atiende = defineModel<string | null>('atiende', { required: true })
const props = defineProps<{
  /** Los que quien lo rellena puede dar; `null`, aún leyéndolos; vacío, no se pudo (OpenClaw sin conectar). */
  disponibles: string[] | null
  /** Los que la persona ya tenía: se ven aunque hoy no estén disponibles, para no quitárselos sin querer. */
  previos?: string[]
  error?: string | null
  /** Cómo se llama cada uno; sin él, su id. */
  nombrar?: (id: string) => string
}>()
const id = useId()

const lista = computed(() => [...new Set([...(props.disponibles ?? []), ...(props.previos ?? [])])])
function poner(elegidos: string[]): void {
  agentes.value = elegidos
  // Siempre uno de los marcados: el gateway rechaza lo contrario.
  if (!atiende.value || !elegidos.includes(atiende.value)) atiende.value = elegidos[0] ?? null
}
function marcar(agente: string, si: boolean): void {
  const antes = agentes.value ?? []
  poner(lista.value.filter((a) => (a === agente ? si : antes.includes(a))))
}
</script>

<template>
  <fieldset class="agentes" :aria-describedby="error ? `${id}-error` : undefined">
    <legend>Agentes que puede usar</legend>
    <div class="opciones">
      <label class="opcion">
        <input type="radio" :name="id" :checked="agentes === null" @change="agentes = null" />Todos
      </label>
      <label class="opcion" :class="{ apagada: !lista.length }">
        <input type="radio" :name="id" :checked="Array.isArray(agentes)" :disabled="!lista.length" @change="poner(previos ?? [])" />Solo estos
      </label>
    </div>
    <p v-if="disponibles && !lista.length" class="fg-meta">No pude leer los agentes de OpenClaw: «Solo estos» no se puede elegir ahora.</p>
    <template v-if="Array.isArray(agentes)">
      <div class="opciones" role="group" aria-label="Agentes">
        <label v-for="a in lista" :key="a" class="opcion">
          <input type="checkbox" :checked="agentes.includes(a)" @change="marcar(a, ($event.target as HTMLInputElement).checked)" />{{ nombrar?.(a) ?? a }}
        </label>
      </div>
      <label v-if="agentes.length > 1" class="atiende">
        <span>La atiende</span>
        <select v-model="atiende">
          <option v-for="a in agentes" :key="a" :value="a">{{ nombrar?.(a) ?? a }}</option>
        </select>
      </label>
    </template>
    <p v-if="error" :id="`${id}-error`" class="error" role="alert">{{ error }}</p>
  </fieldset>
</template>

<style scoped>
.agentes {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin: 0;
  padding: 0;
  border: 0;
  min-width: 0;
}
legend {
  padding: 0 0 10px;
  font-size: 14px;
  font-weight: 550;
}
.agentes p {
  margin: 0;
}
/* Como las opciones de un aparato (ClienteView). */
.opciones {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.opcion {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  max-width: 100%;
  padding: 0 16px;
  border-radius: var(--radio-nodo);
  background: var(--piedra);
  overflow-wrap: anywhere;
  cursor: pointer;
}
.opcion:has(input:checked) {
  background: var(--piedra-alta);
}
.opcion.apagada {
  opacity: 0.42;
  cursor: default;
}
.opcion input {
  flex: none;
  width: 18px;
  height: 18px;
  margin: 0;
  accent-color: var(--hueso);
}
.atiende {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
  font-size: 14px;
}
select {
  height: 44px;
  max-width: 100%;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
}
.error::before {
  content: '';
  display: inline-block;
  width: 12px;
  height: 11px;
  margin-right: 7px;
  vertical-align: -1px;
  background: var(--error);
  clip-path: polygon(50% 0, 100% 100%, 0 100%);
}
</style>
