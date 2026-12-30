<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useTemplateRef } from 'vue'
import { getAgentModels, listAgents, listRoles, listUsers } from '@/api/admin'
import type { AgentModels, AgentRow, Roles, UserRow } from '@/api/types'
import FgBoton from '@/components/FgBoton.vue'
import FichaAgente from '@/components/FichaAgente.vue'
import FichaBaja from '@/components/FichaBaja.vue'
import { enMarcha } from '@/lib/agentePropio'
import { nombreDe, resumen } from '@/lib/agentes'
import { recuperarFoco } from '@/lib/foco'
import { motivoDe, Yo } from '@/lib/roles'
import { useSessionStore } from '@/stores/session'

// Los agentes de OpenClaw: a la izquierda, de quién es cada uno; a la derecha, la ficha del elegido.
const session = useSessionStore()
const agentes = shallowRef<AgentRow[]>([])
const gente = shallowRef<UserRow[]>([])
const roles = shallowRef<Roles>({ permissions: [], roles: [] })
const loaded = ref(false)
const error = ref<string | null>(null)
async function cargar(): Promise<void> {
  try {
    ;[agentes.value, gente.value, roles.value] = await Promise.all([listAgents(), listUsers(), listRoles()])
    error.value = null
  } catch (e) {
    error.value = motivoDe(e) ?? 'No pude leer los agentes.'
  } finally {
    loaded.value = true
  }
}
// Sin ellos (OpenClaw caído) solo se ofrece el modelo que ya tiene.
const modelos = shallowRef<AgentModels>({ default: null, models: [] })
async function cargarModelos(): Promise<void> {
  try {
    modelos.value = await getAgentModels()
  } catch {
    // se queda sin lista
  }
}

const yo = computed(
  () =>
    new Yo(
      session.user?.id,
      session.user?.role === 'owner',
      session.permissions,
      gente.value.find((u) => u.id === session.user?.id)?.allowed_agents ?? null,
      roles.value,
    ),
)
const orden = (a: AgentRow, b: AgentRow) =>
  Number(b.default) - Number(a.default) || nombreDe(a).localeCompare(nombreDe(b), 'es') || a.id.localeCompare(b.id)
// Lo eliminado y quien está de baja ya no cuentan para nada: solo salen para recuperarlos.
const quedan = computed(() => agentes.value.filter((a) => !a.purge_at))
const eliminados = computed(() => agentes.value.filter((a) => a.purge_at).sort(orden))
const presentes = computed(() => gente.value.filter((u) => !u.purge_at))
const grupos = computed(() => [
  ...(
    [
      ['common', 'Comunes'],
      ['own', 'De una persona'],
      ['unmanaged', 'De OpenClaw, sin gestionar'],
    ] as const
  ).map(([kind, titulo]) => ({ titulo, items: quedan.value.filter((a) => a.kind === kind).sort(orden) })),
  ...(eliminados.value.length ? [{ titulo: 'Eliminados', items: eliminados.value }] : []),
])

const elegido = ref<string | null>(null) // null: crear uno
const vez = ref(0) // cada apertura empieza de cero
const sucio = ref(false)
const viendo = ref(false) // en el móvil: la ficha en vez de la lista
const agente = computed(() => agentes.value.find((a) => a.id === elegido.value))
const vista = useTemplateRef<HTMLElement>('vista')
const detalle = useTemplateRef<HTMLElement>('detalle')
const suelta = () => !sucio.value || window.confirm('Hay cambios sin guardar. ¿Los descarto?')
function abrir(id: string | null, ver = true): void {
  if (!suelta()) return
  sucio.value = false
  elegido.value = id
  vez.value += 1
  viendo.value = ver
  // En el móvil la lista desaparece: el foco va al título de la ficha.
  if (ver) void nextTick(() => detalle.value?.querySelector<HTMLElement>('h2')?.focus())
}
const abrirPrimero = () => abrir(grupos.value.flatMap((g) => g.items)[0]?.id ?? null, false)
const enFicha = () => detalle.value?.querySelector('h2')
const enLista = () => vista.value?.querySelector('.lista [aria-current]') ?? vista.value?.querySelector('.acciones button')
function descartar(): void {
  sucio.value = false
  if (elegido.value) return abrir(elegido.value)
  const pulsado = document.activeElement
  abrirPrimero()
  void recuperarFoco(pulsado, enFicha, enLista)
}
async function guardado(id: string): Promise<void> {
  sucio.value = false
  const abierta = vez.value
  await cargar()
  if (vez.value === abierta) abrir(id) // si no, ya está en otra ficha o en la lista
}
function volver(): void {
  if (!suelta()) return
  sucio.value = false
  vez.value += 1
  viendo.value = false
  void recuperarFoco(document.activeElement, enLista)
}
const leyendo = ref(false)
async function entrar(): Promise<void> {
  const pulsado = document.activeElement
  const primera = !agentes.value.length
  leyendo.value = true
  void cargarModelos()
  await cargar()
  leyendo.value = false
  if (!error.value && primera) abrirPrimero()
  if (pulsado !== document.body) void recuperarFoco(pulsado, error.value ? () => pulsado : enFicha, enLista)
}
onMounted(entrar)

// Mientras se prepara o se quita alguno, se mira cada poco cómo va; la ficha abierta conserva lo que haya sin guardar.
const reloj = window.setInterval(async () => {
  if (!agentes.value.some((a) => a.kind !== 'unmanaged' && enMarcha(a, a.purge_at))) return
  try {
    agentes.value = await listAgents()
  } catch {
    // la próxima vez
  }
}, 2000)
onBeforeUnmount(() => window.clearInterval(reloj))
</script>

<template>
  <div ref="vista" class="partida" :class="{ viendo }">
    <header class="titulo">
      <div class="texto">
        <h1 class="fg-h1">Agentes</h1>
        <p class="fg-sub">Quién contesta, con qué modelo y qué puede usar.</p>
      </div>
      <div class="acciones">
        <FgBoton variante="principal" icono="mas" :disabled="!agentes.length" @click="abrir(null)">Crear un agente</FgBoton>
      </div>
    </header>

    <p v-if="error" class="fg-suave" role="alert">{{ error }} <FgBoton tam="sm" :ocupado="leyendo" @click="entrar">Reintentar</FgBoton></p>

    <div v-if="agentes.length" class="dos">
      <div class="lista">
        <section v-for="g in grupos" :key="g.titulo">
          <h2>{{ g.titulo }}</h2>
          <ul>
            <li v-for="a in g.items" :key="a.id">
              <button type="button" class="entrada" :aria-current="elegido === a.id ? 'true' : undefined" @click="abrir(a.id)">
                <b>{{ nombreDe(a) }}</b><small>{{ resumen(a, presentes) }}</small>
              </button>
            </li>
            <li v-if="!g.items.length" class="vacio">Ninguno todavía</li>
          </ul>
        </section>
      </div>
      <div ref="detalle" class="detalle">
        <FgBoton class="volver" tam="sm" @click="volver">‹ Agentes</FgBoton>
        <FichaBaja
          v-if="agente?.purge_at"
          :key="`b${vez}`"
          v-model:sucio="sucio"
          :yo="yo"
          :agente="agente"
          :duena="gente.find((u) => u.id === agente?.user_id)"
          @guardado="guardado"
          @cambiado="cargar"
        />
        <FichaAgente
          v-else-if="agente || elegido === null"
          :key="vez"
          v-model:sucio="sucio"
          :yo="yo"
          :agente="agente"
          :agentes="agentes"
          :gente="presentes"
          :modelos="modelos"
          @guardado="guardado"
          @cambiado="cargar"
          @descartar="descartar"
        />
      </div>
    </div>
    <p v-else-if="!loaded" class="fg-meta">Leyendo los agentes…</p>
  </div>
</template>

<style scoped src="../components/partida.css"></style>
<style scoped>
.lista h2 {
  margin: 0 0 4px;
  padding: 0 12px;
  font: 600 15px/1.4 var(--font-texto);
}
.entrada {
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 2px;
}
</style>
