<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getIsolation, setIsolation } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { Isolation, IsolationSetting } from '@/api/types'
import { toast } from '@/lib/toasts'
import FgBoton from './FgBoton.vue'
import FgConfirmar from './FgConfirmar.vue'

// Los tres ajustes de todo OpenClaw que separan a los agentes entre sí. Se enseñan; cambiarlos se confirma.
const datos = ref<Isolation | null>(null)
const ajustes = computed(() => datos.value?.settings)
const error = ref(false)
const pregunta = ref(false)
const ocupado = ref(false)

const NOMBRES: Record<string, string> = {
  'tools.sessions.visibility': 'Leer otras conversaciones',
  'tools.agentToAgent.enabled': 'Hablar con otros agentes',
  'tools.elevated.enabled': 'Salir de su caja',
}
const bien = (a: IsolationSetting) => a.current === a.proposed
const hechos = computed(() => ajustes.value?.every(bien) ?? false)
const cerrado = (a: IsolationSetting) => (bien(a) ? 'Cerrado' : a.current === null ? 'Sin cerrar (lo que traiga OpenClaw)' : 'Abierto')

async function cargar(): Promise<void> {
  try {
    datos.value = await getIsolation()
    error.value = false
  } catch {
    error.value = true
  }
}
onMounted(cargar)

async function aplicar(): Promise<void> {
  pregunta.value = false
  ocupado.value = true
  try {
    datos.value = await setIsolation()
    toast('ok', datos.value.applied ? 'Agentes separados' : 'Guardado; OpenClaw aún no lo ha aplicado')
  } catch (e) {
    toast('bad', 'No he podido cambiarlo', e instanceof ApiError && e.message === 'audit_unavailable' ? 'No se pudo apuntar en el registro, así que no se ha cambiado nada.' : 'Mira cómo ha quedado y prueba otra vez.')
    await cargar()
  } finally {
    ocupado.value = false
  }
}
</script>

<template>
  <section aria-labelledby="h-aislar" class="bloque">
    <h2 id="h-aislar" class="fg-h2">Separar a los agentes entre sí</h2>
    <p class="fg-suave explica">Lo que cualquier agente de OpenClaw puede hacer fuera de su propia conversación. Vale para todos, también los que no usa Fogar.</p>
    <p v-if="error" role="alert">No pude leerlo de OpenClaw. <FgBoton tam="sm" @click="cargar">Reintentar</FgBoton></p>
    <p v-else-if="!ajustes" class="fg-meta">Leyendo los ajustes…</p>
    <template v-else>
      <dl class="datos" data-testid="aislar">
        <div v-for="a in ajustes" :key="a.key">
          <dt>{{ NOMBRES[a.key] ?? a.key }}</dt>
          <dd>{{ cerrado(a) }}</dd>
        </div>
      </dl>
      <p v-if="datos?.home === 'not_isolated'" role="alert" data-testid="hogar-parado">Mientras «Leer otras conversaciones» siga abierto, Fogar no atiende la conversación del hogar (la tele, Home Assistant).</p>
      <p v-else-if="datos?.home === 'unknown'" role="alert" data-testid="hogar-parado">No sé si OpenClaw separa las conversaciones, así que Fogar no atiende la conversación del hogar.</p>
      <p v-if="hechos && datos?.applied" class="fg-meta">Los tres están cerrados.</p>
      <p v-else-if="hechos" role="status">Guardado, pero OpenClaw todavía no lo ha aplicado. <FgBoton tam="sm" @click="cargar">Mirar otra vez</FgBoton></p>
      <div v-else><FgBoton :ocupado="ocupado" data-testid="separar" @click="pregunta = true">Cerrar los tres</FgBoton></div>
    </template>

    <FgConfirmar v-if="pregunta" titulo="¿Separar a todos los agentes de OpenClaw?" aceptar="Cerrar los tres" @aceptar="aplicar" @cancelar="pregunta = false">
      Ningún agente podrá leer sus otras conversaciones, hablar con otros agentes ni ejecutar fuera de su caja, tampoco los tuyos. Fogar cambia esos tres
      ajustes en OpenClaw y nada más; para volver atrás se cambian allí.
    </FgConfirmar>
  </section>
</template>

<style scoped>
.bloque {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
p,
dl,
dd {
  margin: 0;
}
.datos div {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 0;
  border-top: 1px solid var(--veta);
}
.datos div:first-child {
  border-top: 0;
}
</style>
