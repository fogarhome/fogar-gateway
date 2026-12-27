<script setup lang="ts">
import { onMounted, ref, shallowRef } from 'vue'
import { assignFamily, getFamilies } from '@/api/tools'
import type { ToolFamily } from '@/api/types'
import { motivoDe } from '@/lib/roles'
import FgBoton from './FgBoton.vue'

// Familias del hogar (`tv`, solo admins): qué aparato del hogar ofrece cada una al agente. La elige un
// admin o, si nunca la tuvo nadie, el primero que la declara; se guarda y sobrevive a reinicios. La que
// pierde su aparato (retirado, o «Dejarla libre») queda vacante hasta que un admin la asigne. Lo que se
// ve es lo guardado: tras cada cambio se relee, y la ficha relee el aparato (`cambiada`).
const props = defineProps<{ clientId: string }>()
const emit = defineEmits<{ cambiada: [] }>()

const familias = shallowRef<ToolFamily[]>([])
const ocupado = ref(false)
const error = ref<string | null>(null) // textos fijos: nunca el mensaje del error
const falloCarga = ref(false)

async function cargar(): Promise<void> {
  try {
    familias.value = await getFamilies()
    falloCarga.value = false
  } catch {
    falloCarga.value = true
  }
}
onMounted(() => void cargar())

async function asignar(family: string, deviceId: string | null): Promise<void> {
  if (ocupado.value) return
  ocupado.value = true
  error.value = null
  try {
    await assignFamily(family, deviceId)
    emit('cambiada')
  } catch (e) {
    error.value = motivoDe(e) ?? 'No he podido guardarlo. Prueba otra vez.'
  } finally {
    await cargar()
    ocupado.value = false
  }
}

function estado(f: ToolFamily): string {
  if (f.device_id === null) return 'Sin aparato: ninguno la ofrece hasta que se la des a uno.'
  if (f.device_id !== props.clientId) return 'La tiene otro aparato del hogar.'
  return f.assigned ? 'La tiene este aparato: la asignó un admin.' : 'La tiene este aparato: fue el primero en ofrecerla.'
}
</script>

<template>
  <section v-if="familias.length || falloCarga" class="familias" aria-labelledby="h-familias">
    <h2 id="h-familias" class="fg-h2">Familias del hogar</h2>
    <p class="fg-meta">Cada familia la ofrece al agente un solo aparato del hogar. Darla a otro se la quita al que la tenía. «Dejarla libre» no se la da a nadie: este aparato deja de recibir esas herramientas, y ningún otro las ofrece, hasta que un admin se la dé a uno.</p>
    <p class="fg-meta">Activar o desactivar herramientas va por aparato: al darle la familia a otro, sus herramientas empiezan activadas.</p>
    <ul class="lista">
      <li v-for="f in familias" :key="f.family">
        <span class="nombre"><b>{{ f.family }}</b> <span class="fg-meta">{{ estado(f) }}</span></span>
        <RouterLink v-if="f.device_id && f.device_id !== clientId" :to="`/clientes/${f.device_id}`" class="fg-meta">Ver ese aparato</RouterLink>
        <FgBoton v-if="f.device_id !== clientId || !f.assigned" tam="sm" :ocupado="ocupado" @click="asignar(f.family, clientId)">Dársela a este aparato</FgBoton>
        <FgBoton v-if="f.device_id === clientId" tam="sm" :ocupado="ocupado" @click="asignar(f.family, null)">Dejarla libre</FgBoton>
      </li>
    </ul>
    <p v-if="falloCarga" class="fg-meta" role="alert">No he podido leer las familias. Prueba otra vez.</p>
    <p v-if="error" class="fg-meta" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.familias {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-top: 1px solid var(--veta);
  padding-top: 22px;
}
.familias p {
  margin: 0;
}
.lista {
  list-style: none;
  margin: 0;
  padding: 0;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.lista li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  padding: 12px 16px;
}
.lista li + li {
  border-top: 1px solid var(--veta);
}
.nombre {
  flex: 1 1 220px;
  font-size: 14px;
}
</style>
