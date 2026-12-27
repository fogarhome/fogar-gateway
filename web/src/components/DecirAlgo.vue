<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { listClients, sayThrough } from '@/api/admin'
import { errorCode } from '@/api/haControl'
import type { ClientResponse } from '@/api/types'
import { opcionAvisos, suena } from '@/lib/notifyDevice'
import { toast } from '@/lib/toasts'
import FgBoton from './FgBoton.vue'
import FgCampo from './FgCampo.vue'

// Hablar por un altavoz de la casa (#617): lo escrito suena tal cual, sin pasar por el agente.
const emit = defineEmits<{ salir: [] }>()

const MAX = 1000 // TEXT_MAX de announce_routes.py
const MOTIVOS: Record<string, string> = {
  device_offline: 'Está apagado o sin conexión.',
  device_no_audio: 'Está conectado, pero ahora no puede sonar.',
  push_disabled: 'Tiene los avisos apagados.',
  device_not_found: 'Ese aparato ya no está en la casa.',
  tts_unavailable: 'La voz de Fogar no funciona ahora mismo.',
  busy: 'Aún tiene avisos por decir. Espera un poco.',
  missing_scope: 'Tu rol ya no te deja hacerlo.',
  role_not_allowed: 'Tu rol ya no te deja hacerlo.',
  network: 'Sin conexión con el gateway.',
}

const aparatos = shallowRef<ClientResponse[] | null>(null)
const fallo = ref(false)
const destino = ref('')
const texto = ref('')
const ocupado = ref(false)

const largo = computed(() => (texto.value.length > MAX ? `Como mucho ${MAX} caracteres.` : null))
const nombre = (a: ClientResponse) => (a.connected === false ? `${a.name} (sin conexión)` : a.name)

async function cargar(): Promise<void> {
  try {
    aparatos.value = (await listClients()).filter((a) => !a.user_id && a.client_type !== 'ha' && suena(a) && opcionAvisos(a))
    fallo.value = false
    if (!aparatos.value.some((a) => a.id === destino.value))
      destino.value = (aparatos.value.find((a) => a.connected) ?? aparatos.value[0])?.id ?? ''
  } catch (e) {
    if (errorCode(e) === 'unauthorized') return emit('salir')
    fallo.value = true
  }
}
onMounted(cargar)

async function decir(): Promise<void> {
  if (ocupado.value || !destino.value || !texto.value.trim() || largo.value) return
  ocupado.value = true
  try {
    await sayThrough(destino.value, texto.value.trim())
    texto.value = ''
    toast('ok', `Enviado a ${aparatos.value?.find((a) => a.id === destino.value)?.name ?? 'el altavoz'}`)
  } catch (e) {
    const code = errorCode(e)
    if (code === 'unauthorized') return emit('salir')
    toast('bad', 'No ha podido sonar', MOTIVOS[code] ?? 'Prueba otra vez.')
    void cargar()
  } finally {
    ocupado.value = false
  }
}
</script>

<template>
  <section class="decir" data-testid="decir" aria-labelledby="h-decir">
    <h2 id="h-decir" class="fg-h2">Decir algo por un altavoz</h2>
    <p v-if="fallo" class="fg-meta" role="status">
      No he podido cargar los altavoces. <FgBoton tam="sm" @click="cargar">Probar otra vez</FgBoton>
    </p>
    <p v-else-if="aparatos && !aparatos.length" class="fg-meta">No hay ningún aparato de la casa que pueda sonar.</p>
    <form v-else-if="aparatos" novalidate @submit.prevent="decir">
      <div class="campo">
        <label for="decir-destino">Dónde</label>
        <select id="decir-destino" v-model="destino">
          <option v-for="a in aparatos" :key="a.id" :value="a.id">{{ nombre(a) }}</option>
        </select>
      </div>
      <FgCampo v-model="texto" class="texto" etiqueta="Qué dice" placeholder="La cena está lista" autocomplete="off" :error="largo" />
      <FgBoton type="submit" variante="principal" :ocupado="ocupado" :disabled="!texto.trim() || Boolean(largo)">Decirlo</FgBoton>
    </form>
  </section>
</template>

<style scoped>
.decir {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
form {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 16px;
  align-items: flex-end;
}
.campo {
  display: flex;
  flex: 1 1 200px;
  flex-direction: column;
  gap: 8px;
  max-width: 280px;
}
.texto {
  flex: 2 1 260px;
}
label {
  font-size: 14px;
  font-weight: 550;
}
select {
  height: 44px;
  padding: 0 14px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
  font-size: 15px;
}
</style>
