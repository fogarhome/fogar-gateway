<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { getHome, updateHome } from '@/api/admin'
import { ApiError } from '@/api/http'
import FgBoton from '@/components/FgBoton.vue'
import FgIcono from '@/components/FgIcono.vue'
import { API_ERROR, ownText } from '@/lib/labels'
import { toast } from '@/lib/toasts'

// Ajustes → Hora: la zona horaria del hogar. Sin una guardada se propone la de este navegador, pero no
// se guarda sola: quien configura puede estar en otro país.
const local = Intl.DateTimeFormat().resolvedOptions().timeZone
const guardada = ref<string | null>(null)
const elegida = ref('')
const loaded = ref(false)
const error = ref(false)
const guardando = ref(false)
const selector = ref<HTMLSelectElement | null>(null)

// La guardada y la del navegador pueden ser nombres antiguos que la lista no trae.
const zonas = computed(() =>
  [...new Set([...Intl.supportedValuesOf('timeZone'), 'UTC', local, guardada.value ?? local])].sort(),
)

const ahora = ref(new Date())
const reloj = setInterval(() => (ahora.value = new Date()), 1000)
onUnmounted(() => clearInterval(reloj))
const hora = computed(() => {
  try {
    return new Intl.DateTimeFormat('es', { timeZone: elegida.value, weekday: 'long', hour: '2-digit', minute: '2-digit' }).format(ahora.value)
  } catch {
    return null // una zona que el gateway conoce y este navegador no
  }
})

async function cargar(): Promise<void> {
  error.value = false
  try {
    guardada.value = (await getHome()).timezone ?? null
    elegida.value = guardada.value ?? local
    loaded.value = true
  } catch {
    error.value = true
  }
}
onMounted(cargar)

async function guardar(): Promise<void> {
  guardando.value = true
  try {
    guardada.value = (await updateHome({ timezone: elegida.value })).timezone ?? null
    toast('ok', 'Zona horaria guardada')
  } catch (e) {
    const texto = e instanceof ApiError ? ownText(API_ERROR, e.message) : undefined
    toast('bad', 'No he podido guardarla', texto ?? 'Prueba otra vez.')
  } finally {
    guardando.value = false
    await nextTick()
    selector.value?.focus() // el botón se apaga al guardar y se llevaría el foco
  }
}
</script>

<template>
  <div class="pantalla">
    <header class="titulo">
      <RouterLink to="/ajustes" class="volver fg-meta"><FgIcono nombre="izquierda" :tam="16" />Ajustes</RouterLink>
      <h1 class="fg-h1">Hora</h1>
      <p class="fg-sub">Con esta hora suenan los recordatorios y empieza el día de las conversaciones.</p>
    </header>

    <p v-if="error" class="fg-suave" role="alert">
      No pude leer la zona horaria. <FgBoton tam="sm" @click="cargar">Reintentar</FgBoton>
    </p>
    <p v-else-if="!loaded" class="fg-meta">Leyendo la zona horaria…</p>
    <form v-else @submit.prevent="guardar">
      <label>
        <span>Zona horaria de la casa</span>
        <select ref="selector" v-model="elegida" :disabled="guardando" aria-describedby="hora-nota">
          <option v-for="z in zonas" :key="z" :value="z">{{ z.replaceAll('_', ' ') }}</option>
        </select>
      </label>
      <p id="hora-nota" class="fg-meta">
        <template v-if="hora">Allí es {{ hora }}.</template>
        <template v-if="!guardada">
          Aún no hay ninguna guardada{{ elegida === local ? ': esta es la de tu navegador' : '' }}.
        </template>
      </p>
      <FgBoton type="submit" variante="principal" :ocupado="guardando" :disabled="elegida === guardada">Guardar</FgBoton>
    </form>
  </div>
</template>

<style scoped>
.pantalla {
  display: flex;
  flex-direction: column;
  gap: 28px;
  max-width: 720px;
}
.titulo,
label {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.volver {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  align-self: flex-start;
  min-height: 32px;
}
.volver:hover {
  color: var(--hueso);
}
form {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 16px;
}
label {
  width: 100%;
  max-width: 360px;
}
/* Como el selector de «Avisos en…». */
select {
  height: 44px;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
}
form p {
  margin: 0;
}
</style>
