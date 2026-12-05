<script setup lang="ts">
import { ref } from 'vue'
import { setToolEnabled } from '@/api/tools'
import type { DeviceTools } from '@/api/types'
import FgEstado from './FgEstado.vue'

// Lo que el aparato ofrece al agente (#480): su familia, sus herramientas y si está conectado (tiene
// /events abierto). Las que piden confirmación el gateway nunca las ofrece. Un admin (`levels` de
// /auth/me) puede activar o desactivar cada una; quien decide es el gateway: el interruptor enseña lo
// guardado y cambia cuando el gateway lo acepta.
const props = defineProps<{ tools: DeviceTools; clientId?: string; admin?: boolean }>()
const emit = defineEmits<{ 'update:tools': [tools: DeviceTools] }>()

const ocupado = ref(false)
const error = ref(false) // un texto fijo: nunca el mensaje del error

async function cambiar(name: string, e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const enabled = input.checked
  input.checked = !enabled // hasta que el gateway lo acepte
  if (ocupado.value || !props.clientId) return
  ocupado.value = true
  error.value = false
  try {
    await setToolEnabled(props.clientId, name, enabled)
    emit('update:tools', {
      ...props.tools,
      tools: props.tools.tools.map((t) => (t.name === name ? { ...t, enabled } : t)),
    })
  } catch {
    error.value = true
  } finally {
    ocupado.value = false
  }
}
</script>

<template>
  <section class="herramientas" aria-labelledby="h-herramientas">
    <h2 id="h-herramientas" class="fg-h2">Herramientas para el agente</h2>
    <p class="fg-meta cab">
      Familia <b>{{ tools.family }}</b>
      <FgEstado :tono="tools.online ? 'ok' : 'off'" :texto="tools.online ? 'Conectada' : 'Desconectada'" />
    </p>
    <ul class="lista">
      <li v-for="t in tools.tools" :key="t.name" :class="{ apagada: t.enabled === false }">
        <code>{{ t.name }}</code>
        <span v-if="t.confirm" class="fg-meta">pide confirmación: Fogar no la ofrece al agente</span>
        <label v-if="admin" class="interruptor">
          <input
            type="checkbox"
            role="switch"
            :checked="t.enabled !== false"
            :disabled="ocupado"
            :aria-label="`Ofrecer ${t.name} al agente`"
            @change="cambiar(t.name, $event)"
          />
          {{ t.enabled === false ? 'Desactivada' : 'Activa' }}
        </label>
        <span v-else-if="t.enabled === false" class="fg-meta">desactivada por un admin</span>
      </li>
    </ul>
    <p v-if="error" class="fg-meta" role="alert">No he podido guardarlo. Prueba otra vez.</p>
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
.herramientas p {
  margin: 0;
}
.cab {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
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
.lista li.apagada code {
  opacity: 0.6;
  text-decoration: line-through;
}
.interruptor {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
</style>
