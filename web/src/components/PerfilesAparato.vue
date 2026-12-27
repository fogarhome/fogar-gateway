<script setup lang="ts">
import { onMounted, ref, shallowRef } from 'vue'
import { errorCode } from '@/api/haControl'
import { deleteProfile, getProfiles, linkProfile } from '@/api/tools'
import type { DeviceProfile, UserRow } from '@/api/types'
import { motivoDe } from '@/lib/roles'
import { profileError } from '@/lib/tools'
import FgBoton from './FgBoton.vue'

// Perfiles personales del aparato (#480, solo admins): cada uno se enlaza con una persona de Fogar
// (un perfil por persona y familia). Lo que se ve es lo guardado: tras cada cambio se relee.
const props = defineProps<{ clientId: string; personas: UserRow[] }>()

const perfiles = shallowRef<DeviceProfile[]>([])
const error = ref<string | null>(null)
const ocupado = ref(false)
const falloCarga = ref(false) // un texto fijo: nunca el mensaje del error

async function cargar(): Promise<void> {
  try {
    perfiles.value = await getProfiles(props.clientId)
    falloCarga.value = false
  } catch {
    falloCarga.value = true
  }
}
onMounted(() => void cargar())

async function cambiar(p: DeviceProfile, e: Event): Promise<void> {
  const select = e.target as HTMLSelectElement
  const elegida = select.value || null
  select.value = p.user?.id ?? '' // el selector enseña lo guardado: cambia cuando el gateway lo acepta
  await guardar(() => linkProfile(props.clientId, p.id, elegida))
}
const quitar = (p: DeviceProfile) => guardar(() => deleteProfile(props.clientId, p.id))

async function guardar(accion: () => Promise<void>): Promise<void> {
  if (ocupado.value) return
  ocupado.value = true
  error.value = null
  try {
    await accion()
  } catch (e) {
    error.value = motivoDe(e) ?? profileError(errorCode(e))
  } finally {
    await cargar()
    ocupado.value = false
  }
}
</script>

<template>
  <section v-if="perfiles.length || falloCarga" class="perfiles" aria-labelledby="h-perfiles">
    <h2 id="h-perfiles" class="fg-h2">Perfiles personales</h2>
    <p class="fg-meta">Cada perfil del aparato pertenece a una persona. Solo en su conversación privada el agente usa su perfil.</p>
    <ul class="lista">
      <li v-for="(p, i) in perfiles" :key="p.id">
        <label :for="`perfil-${i}`">{{ p.label }} <code class="fg-meta">{{ p.id }}</code></label>
        <select :id="`perfil-${i}`" :value="p.user?.id ?? ''" :disabled="ocupado" @change="cambiar(p, $event)">
          <option value="">Sin enlazar</option>
          <option v-for="u in personas.filter((x) => x.is_active || x.id === p.user?.id)" :key="u.id" :value="u.id">{{ u.display_name }}</option>
        </select>
        <template v-if="!p.present">
          <span class="fg-meta">El aparato ya no lo declara.</span>
          <FgBoton tam="sm" :disabled="ocupado" :aria-label="`Quitar el perfil ${p.label}`" @click="quitar(p)">Quitar</FgBoton>
        </template>
      </li>
    </ul>
    <p v-if="falloCarga" class="fg-meta" role="alert">No he podido leer los perfiles. Prueba otra vez.</p>
    <p v-if="error" class="fg-meta" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.perfiles {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-top: 1px solid var(--veta);
  padding-top: 22px;
}
.perfiles p {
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
label {
  flex: 1 1 220px;
  font-size: 14px;
  font-weight: 550;
}
select {
  height: 36px;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
  font-size: 14px;
}
</style>
