<script setup lang="ts">
import { onMounted, ref, shallowRef } from 'vue'
import { CALLS_PAGE, getToolCalls } from '@/api/tools'
import type { ToolCallRow } from '@/api/types'
import { formatDateTime } from '@/lib/format'
import { callOutcome } from '@/lib/tools'
import FgBoton from './FgBoton.vue'

// «Actividad de herramientas» (#480, solo admins), como «Actividad de la casa»: cada llamada del
// agente a un aparato, lo más reciente primero. El registro no guarda argumentos ni resultados.
const filas = shallowRef<ToolCallRow[]>([])
const hayMas = ref(false)
const cargandoMas = ref(false)
const fallo = ref(false) // un texto fijo: nunca el mensaje del error

onMounted(async () => {
  try {
    filas.value = await getToolCalls()
    hayMas.value = filas.value.length === CALLS_PAGE
  } catch {
    fallo.value = true
  }
})

async function verMas(): Promise<void> {
  const ultima = filas.value.at(-1)
  if (!ultima || cargandoMas.value) return
  cargandoMas.value = true
  try {
    const mas = await getToolCalls(ultima.id)
    filas.value = [...filas.value, ...mas.filter((f) => f.id < ultima.id)]
    hayMas.value = mas.length === CALLS_PAGE
    fallo.value = false
  } catch {
    fallo.value = true // el botón sigue ahí para probar otra vez
  } finally {
    cargandoMas.value = false
  }
}

// `device: null` = un aparato que ya no existe.
const quien = (f: ToolCallRow) => [f.device?.name ?? 'aparato borrado', f.user?.name].filter(Boolean).join(' · ')
</script>

<template>
  <section class="actividad" data-testid="actividad-herramientas" aria-labelledby="h-actividad-herramientas">
    <h2 id="h-actividad-herramientas" class="fg-h2">Actividad de herramientas</h2>
    <ul v-if="filas.length" class="registro">
      <li v-for="f in filas" :key="f.id" class="hecho">
        <code class="que">{{ f.tool }}</code>
        <span class="fg-meta">{{ quien(f) }}</span>
        <span class="fg-meta" :class="{ mal: f.outcome !== 'ok' }">{{ callOutcome(f.outcome) }} · {{ f.ms }} ms</span>
        <time class="fg-meta" :datetime="f.at">{{ formatDateTime(f.at) }}</time>
      </li>
    </ul>
    <p v-else-if="!fallo" class="fg-meta">Aquí se apunta cada herramienta que el agente usa en un aparato: cuál, dónde, para quién y cómo acabó.</p>
    <p v-if="fallo" class="fg-meta" role="alert">No he podido leer la actividad. Prueba otra vez.</p>
    <FgBoton v-if="hayMas" class="mas" tam="sm" :ocupado="cargandoMas" @click="verMas">Ver más</FgBoton>
  </section>
</template>

<style scoped>
.actividad {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.registro {
  list-style: none;
  margin: 0;
  padding: 0;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.hecho {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1.5fr) minmax(0, 1.5fr) auto;
  gap: 4px 16px;
  align-items: center;
  padding: 12px 16px;
}
.hecho + .hecho {
  border-top: 1px solid var(--veta);
}
.que {
  min-width: 0;
  overflow-wrap: anywhere;
}
.mal {
  color: var(--degradado);
}
.mas {
  align-self: flex-start;
}
@media (max-width: 760px) {
  .hecho {
    grid-template-columns: minmax(0, 1fr) auto;
  }
}
</style>
