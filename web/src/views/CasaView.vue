<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useRouter } from 'vue-router'
import { followHaStream } from '@/api/haStream'
import type { StreamConnection } from '@/api/stateStream'
import type { HaSnapshot, HaStreamEvent, HaSummary } from '@/api/types'
import FgCampo from '@/components/FgCampo.vue'
import { agrupar, aplicarEstado, estadoLegible, filtrar, textoCabecera } from '@/lib/casa'
import { formatRelative } from '@/lib/format'
import { useLiveStore } from '@/stores/live'
import { useSessionStore } from '@/stores/session'

// La casa de Home Assistant, en vivo y de solo lectura (#462): lo que Fogar sabe de las plantas,
// las áreas y las entidades. Nada de aquí escribe en HA.
const live = useLiveStore()
const session = useSessionStore()
const router = useRouter()

const resumen = shallowRef<HaSummary | null>(null)
const snapshot = shallowRef<HaSnapshot | null>(null)
const conexion = ref<StreamConnection>('connecting')
const texto = ref('')
const dominio = ref('')
const prohibido = ref(false)

function recibir(evento: HaStreamEvent): void {
  if (evento.type === 'status') {
    resumen.value = evento
    // Fuera de `ready` el gateway ya borró su copia: tampoco se enseña la vieja.
    if (evento.status !== 'ready') snapshot.value = null
  } else if (evento.type === 'snapshot') snapshot.value = evento
  else if (snapshot.value) snapshot.value = aplicarEstado(snapshot.value, evento)
}

// «sincronizado hace …» se mueve solo con el reloj.
const ahora = ref(new Date())
let reloj: ReturnType<typeof setInterval> | null = null

let parar: (() => void) | null = null
onMounted(() => {
  reloj = setInterval(() => (ahora.value = new Date()), 30_000)
  if (!session.token) return
  parar = followHaStream({
    token: session.token,
    onEvent: recibir,
    onConnection: (c) => (conexion.value = c),
    onUnauthorized: () => {
      session.signOut()
      void router?.replace('/conectar')
    },
    // Sin `home:read` la sesión sigue valiendo: solo se avisa.
    onForbidden: () => (prohibido.value = true),
  })
})
onBeforeUnmount(() => {
  parar?.()
  if (reloj) clearInterval(reloj)
})

const puente = computed(() => live.state?.home_assistant?.connected === true)
const titulo = computed(() => (prohibido.value ? 'No tienes permiso para ver la casa' : textoCabecera(resumen.value, puente.value)))
const frescura = computed(() => {
  if (prohibido.value) return 'Pide a un administrador que te dé acceso al hogar.'
  if (conexion.value === 'offline') return 'Sin conexión con el gateway'
  if (!resumen.value) return 'Conectando…'
  const { status, synced_at, ha_version } = resumen.value
  const sincronizado = status === 'ready' && synced_at ? ` · sincronizado ${formatRelative(synced_at, ahora.value)}` : ''
  const version = ha_version ? ` · HA ${ha_version}` : ''
  return `En vivo${sincronizado}${version}`
})

const plantas = computed(() => (snapshot.value ? agrupar(snapshot.value) : []))
const dominios = computed(() => [...new Set(plantas.value.flatMap((p) => p.areas.flatMap((a) => a.entidades.map((e) => e.domain))))].sort())
const visibles = computed(() => filtrar(plantas.value, texto.value, dominio.value))
const hayEntidades = computed(() => plantas.value.length > 0)
</script>

<template>
  <div class="pantalla">
    <header class="titulo">
      <h1 class="fg-h1" aria-live="polite">{{ titulo }}</h1>
      <p class="fg-meta">{{ frescura }}</p>
    </header>

    <div v-if="hayEntidades" class="filtros">
      <FgCampo v-model="texto" etiqueta="Buscar" type="search" placeholder="Nombre o entity_id" />
      <div class="campo">
        <label for="casa-dominio">Tipo</label>
        <select id="casa-dominio" v-model="dominio">
          <option value="">Todos</option>
          <option v-for="d in dominios" :key="d" :value="d">{{ d }}</option>
        </select>
      </div>
    </div>

    <template v-if="visibles.length">
      <section v-for="p in visibles" :key="p.id ?? 'sin-planta'" class="planta">
        <h2 class="fg-h2">{{ p.nombre }}</h2>
        <section v-for="a in p.areas" :key="a.id ?? 'sin-area'" class="area">
          <h3 class="area-titulo">{{ a.nombre }} <small>· {{ a.entidades.length }}</small></h3>
          <ul class="entidades">
            <li v-for="e in a.entidades" :key="e.entity_id" class="entidad">
              <span class="nombre">
                {{ e.name || e.entity_id }}
                <span v-if="e.exposed === true" class="assist" data-testid="assist" title="Visible para Assist">Assist</span>
              </span>
              <code class="fg-meta id">{{ e.entity_id }}</code>
              <span class="estado" :class="{ tenue: e.state === null || e.state === 'unavailable' || e.state === 'unknown' }">{{ estadoLegible(e) }}</span>
            </li>
          </ul>
        </section>
      </section>
    </template>
    <p v-else-if="hayEntidades" class="fg-meta">Nada coincide con la búsqueda.</p>
    <p v-else-if="snapshot" class="fg-meta">Home Assistant no tiene entidades que enseñar.</p>
    <p v-else-if="!prohibido" class="fg-meta">Aquí aparece la casa en cuanto Home Assistant se sincronice con Fogar.</p>
  </div>
</template>

<style scoped>
.pantalla {
  display: flex;
  flex-direction: column;
  gap: 28px;
}
.titulo {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.filtros {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 16px;
  align-items: flex-end;
}
.filtros > * {
  flex: 1 1 240px;
  max-width: 360px;
}
.campo {
  display: flex;
  flex-direction: column;
  gap: 8px;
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
.planta {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.area {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.area-titulo {
  margin: 0;
  font: 600 15px/1.3 var(--font-texto);
  color: var(--hueso-suave);
}
.area-titulo small {
  font-weight: 400;
  color: var(--hueso-tenue);
}
.entidades {
  list-style: none;
  margin: 0;
  padding: 0;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.entidad {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 2fr) minmax(0, 1fr);
  gap: 4px 16px;
  align-items: baseline;
  padding: 12px 16px;
}
.entidad + .entidad {
  border-top: 1px solid var(--veta);
}
.nombre {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.id {
  overflow-wrap: anywhere;
}
.estado {
  text-align: right;
}
.estado.tenue {
  color: var(--hueso-tenue);
}
.assist {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--velo);
  font-size: 12px;
  font-weight: 550;
  color: var(--hueso-suave);
}
@media (max-width: 760px) {
  .entidad {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .id {
    grid-column: 1 / -1;
    order: 3;
  }
}
</style>
