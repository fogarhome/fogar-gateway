<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useTemplateRef } from 'vue'
import { getAgentsExecution, getConversationAgents, getHome, listClients, listRoles, listUsers, updateHome } from '@/api/admin'
import type { AgentExecution, ClientResponse, Home, OwnAgent, Roles, UserRow } from '@/api/types'
import AvisosEn from '@/components/AvisosEn.vue'
import FgBoton from '@/components/FgBoton.vue'
import FichaPersona from '@/components/FichaPersona.vue'
import FichaRol from '@/components/FichaRol.vue'
import { enMarcha } from '@/lib/agentePropio'
import { opcionAvisos } from '@/lib/notifyDevice'
import { rolDe, Yo } from '@/lib/roles'
import { useSessionStore } from '@/stores/session'

// Personas y roles: a la izquierda, quién hay bajo cada rol; a la derecha, la ficha de lo elegido.
const session = useSessionStore()
const items = shallowRef<UserRow[]>([])
const datos = shallowRef<Roles>({ permissions: [], roles: [] })
const home = shallowRef<Home | null>(null)
// Los aparatos, aparte: un fallo aquí no tumba Personas.
const aparatos = shallowRef<ClientResponse[] | null>(null)
const aparatosError = ref(false)
const loaded = ref(false)
const error = ref<string | null>(null)

async function cargar(): Promise<void> {
  try {
    ;[items.value, datos.value, home.value] = await Promise.all([listUsers(), listRoles(), getHome()])
    error.value = null
  } catch {
    error.value = 'No pude leer las personas.'
  } finally {
    loaded.value = true
  }
}
async function cargarAparatos(): Promise<void> {
  try {
    aparatos.value = await listClients()
    aparatosError.value = false
  } catch {
    aparatosError.value = true
  }
}
// Los agentes que quien mira puede dar. Sin ellos (OpenClaw caído) no se puede limitar a nadie.
const agentesMios = shallowRef<string[] | null>(null) // null: aún leyéndolos
async function cargarAgentes(): Promise<void> {
  try {
    agentesMios.value = (await getConversationAgents()).agents
  } catch {
    agentesMios.value ??= []
  }
}
// Dónde ejecuta cada agente: un dato de más en la ficha. Sin él (OpenClaw caído, sin permiso) no se enseña.
const ejecucion = shallowRef<AgentExecution[]>([])
async function cargarEjecucion(): Promise<void> {
  try {
    ejecucion.value = await getAgentsExecution()
  } catch {
    ejecucion.value = []
  }
}

const yo = computed(
  () =>
    new Yo(
      session.user?.id,
      session.user?.role === 'owner',
      session.permissions,
      items.value.find((u) => u.id === session.user?.id)?.allowed_agents ?? null,
      datos.value,
    ),
)
const grupos = computed(() => {
  const conocidos = new Set(datos.value.roles.map((r) => r.id))
  const sueltas = items.value.filter((u) => !conocidos.has(rolDe(u)))
  return datos.value.roles.map((r) => ({
    rol: r,
    gente: [...items.value.filter((u) => rolDe(u) === r.id), ...(r.id === 'member' ? sueltas : [])],
  }))
})

type Eleccion = { que: 'persona'; id?: string; rol?: string } | { que: 'rol'; id?: string; de?: string }
const elegido = ref<Eleccion | null>(null)
const vez = ref(0) // cada apertura empieza de cero
const sucio = ref(false)
const viendo = ref(false) // en el móvil: la ficha en vez de la lista
const persona = computed(() => items.value.find((u) => elegido.value?.que === 'persona' && u.id === elegido.value.id))
const rol = computed(() => (elegido.value?.que === 'rol' ? yo.value.rol(elegido.value.id ?? '') : undefined))
const de = computed(() => (elegido.value?.que === 'rol' ? yo.value.rol(elegido.value.de ?? '') : undefined))
const actual = (que: Eleccion['que'], id: string) => (elegido.value?.que === que && elegido.value.id === id ? 'true' : undefined)

const detalle = useTemplateRef<HTMLElement>('detalle')
function abrir(e: Eleccion, ver = true): void {
  if (sucio.value && !window.confirm('Hay cambios sin guardar. ¿Los descarto?')) return
  sucio.value = false
  elegido.value = e
  vez.value += 1
  viendo.value = ver
  // En el móvil la lista desaparece: el foco va al título de la ficha.
  if (ver) void nextTick(() => detalle.value?.querySelector<HTMLElement>('h2')?.focus())
}
const abrirYo = (ver = false) => abrir({ que: 'persona', id: items.value.find((u) => u.id === session.user?.id)?.id ?? items.value[0]?.id }, ver)
function descartar(): void {
  sucio.value = false
  if (elegido.value?.id) abrir({ que: elegido.value.que, id: elegido.value.id })
  else abrirYo()
}
async function guardado(que: Eleccion['que'], id: string): Promise<void> {
  sucio.value = false
  await Promise.all([cargar(), cargarAparatos()])
  abrir({ que, id })
}
async function quitado(): Promise<void> {
  sucio.value = false
  await Promise.all([cargar(), cargarAparatos()])
  abrirYo()
}
function volver(): void {
  if (sucio.value && !window.confirm('Hay cambios sin guardar. ¿Los descarto?')) return
  sucio.value = false
  vez.value += 1
  viendo.value = false
}

onMounted(async () => {
  void cargarAgentes()
  void cargarEjecucion()
  void cargarAparatos()
  await cargar()
  if (items.value.length) abrirYo()
})

// Los avisos de lo común (#407) pueden sonar en cualquier aparato activo del hogar, también en el
// de una persona activa; la lista ya viene sin los retirados (lib/notifyDevice quita los
// desactivados y los que tienen los avisos apagados, y marca los que solo leen).
const opcionesAvisos = computed(() => {
  const personas = new Map(items.value.map((u) => [u.id, u]))
  return (aparatos.value ?? []).flatMap((c) => {
    if (!c.user_id) return opcionAvisos(c) ?? []
    const u = personas.get(c.user_id)
    return u?.is_active ? (opcionAvisos(c, `${c.name} · de ${u.display_name}`) ?? []) : []
  })
})
async function guardarAvisos(id: string | null): Promise<void> {
  home.value = await updateHome({ notify_client_id: id })
}
const compartido = computed(() => items.value.some((u) => u.agent_shared))
// Mientras se prepara el agente de alguien, se mira cada poco cómo va.
const reloj = window.setInterval(async () => {
  if (!items.value.some((u) => enMarcha(u.own_agent))) return
  try {
    items.value = await listUsers()
  } catch {
    // la próxima vez
  }
}, 2000)
onBeforeUnmount(() => window.clearInterval(reloj))
const notaPropio = (a: OwnAgent) => (a.state === 'ready' ? 'Agente propio' : enMarcha(a) ? 'Preparando su agente…' : 'Su agente necesita atención')
const nota = (u: UserRow) =>
  !u.is_active ? 'Desactivada' : u.own_agent ? notaPropio(u.own_agent) : u.allowed_agents === null ? 'Todos los agentes' : u.allowed_agents.join(', ') || 'Ningún agente'
</script>

<template>
  <div class="personas" :class="{ viendo }">
    <header class="titulo">
      <div class="texto">
        <h1 class="fg-h1">Personas</h1>
        <p class="fg-sub">Quién entra en este Fogar y qué puede hacer.</p>
      </div>
      <div class="acciones">
        <FgBoton v-if="session.can('roles')" @click="abrir({ que: 'rol' })">Crear un rol</FgBoton>
        <FgBoton variante="principal" icono="mas" @click="abrir({ que: 'persona' })">Añadir una persona</FgBoton>
      </div>
    </header>

    <p v-if="error" class="fg-suave" role="alert">{{ error }} <FgBoton tam="sm" @click="cargar">Reintentar</FgBoton></p>

    <div v-if="datos.roles.length" class="dos">
      <div class="lista">
        <section v-for="g in grupos" :key="g.rol.id">
          <h2>
            <button type="button" class="rol" :aria-current="actual('rol', g.rol.id)" @click="abrir({ que: 'rol', id: g.rol.id })">
              {{ g.rol.name }}<small>Permisos</small>
            </button>
          </h2>
          <ul>
            <li v-for="u in g.gente" :key="u.id">
              <button type="button" class="persona" :aria-current="actual('persona', u.id)" @click="abrir({ que: 'persona', id: u.id })">
                <b>{{ u.display_name }}</b><small>{{ nota(u) }}</small>
              </button>
            </li>
            <li v-if="!g.gente.length" class="vacio">Nadie todavía</li>
          </ul>
        </section>
      </div>
      <div ref="detalle" class="detalle">
        <FgBoton class="volver" tam="sm" @click="volver">‹ Personas</FgBoton>
        <FichaPersona
          v-if="elegido?.que === 'persona' && (persona || !elegido.id)"
          :key="`p${vez}`"
          v-model:sucio="sucio"
          :yo="yo"
          :persona="persona"
          :rol-inicial="elegido.rol"
          :agentes="agentesMios"
          :ejecucion="ejecucion.find((e) => e.agent === persona?.effective_agent)"
          :aparatos="aparatos && aparatos.filter((a) => a.user_id === persona?.id)"
          @guardado="guardado('persona', $event)"
          @cambiado="cargar(), cargarAparatos()"
          @borrada="quitado"
          @descartar="descartar"
          @rol="abrir({ que: 'rol', id: $event })"
        />
        <FichaRol
          v-else-if="elegido?.que === 'rol' && (rol || !elegido.id)"
          :key="`r${vez}`"
          v-model:sucio="sucio"
          :yo="yo"
          :rol="rol"
          :de="de"
          :gente="items"
          @guardado="guardado('rol', $event)"
          @borrado="quitado"
          @descartar="descartar"
          @copiar="abrir({ que: 'rol', de: $event })"
          @persona="(id, r) => abrir({ que: 'persona', id, rol: r })"
        />
      </div>
    </div>
    <p v-else-if="!loaded" class="fg-meta">Leyendo las personas…</p>

    <footer v-if="home" class="hogar">
      <p v-if="compartido" class="aviso">
        Las personas con el agente «compartido» hablan con el mismo agente de OpenClaw: su memoria es común aunque las
        conversaciones sean privadas, y puede contar en un sitio algo dicho en otro. Para separarlos, dale a cada una su
        agente (<code>fogar-gw users edit REF --agent AGENT</code>).
      </p>
      <p class="fg-meta">Lo común lo atiende «{{ home.agent ?? 'el agente por defecto' }}».</p>
      <template v-if="session.can('settings')">
        <p v-if="aparatosError" class="fg-meta">No pude leer los aparatos del hogar para elegir dónde suenan sus avisos.</p>
        <AvisosEn
          v-else-if="aparatos"
          etiqueta="Avisos del hogar en…"
          :opciones="opcionesAvisos"
          :elegido="home.notify_client_id ?? null"
          :guardar="guardarAvisos"
        />
      </template>
    </footer>
  </div>
</template>

<style scoped>
.personas {
  display: flex;
  flex-direction: column;
  gap: 32px;
}
.titulo {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
}
.texto {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.acciones {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.dos {
  display: grid;
  grid-template-columns: minmax(260px, 380px) minmax(0, 1fr);
  gap: 48px;
  align-items: start;
}
.lista {
  display: flex;
  flex-direction: column;
  gap: 26px;
}
h2 {
  margin: 0;
  font: inherit;
}
.lista ul {
  margin: 0 0 0 12px;
  padding: 0 0 0 6px;
  border-left: 1px solid var(--veta);
  list-style: none;
}
.rol,
.persona {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 12px;
  border: 0;
  border-radius: var(--radio-nodo);
  background: none;
  color: var(--hueso);
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}
.rol {
  min-height: 44px;
  font-size: 15px;
  font-weight: 600;
}
.persona {
  min-height: 52px;
}
.persona b {
  font-weight: 500;
}
.lista small {
  font-size: 13px;
  font-weight: 400;
  color: var(--hueso-tenue);
  text-align: right;
}
@media (hover: hover) {
  .rol:hover,
  .persona:hover {
    background: rgb(236 230 220 / 0.04);
  }
}
.lista [aria-current='true'] {
  background: var(--piedra-alta);
}
.vacio {
  padding: 8px 12px;
  font-size: 13px;
  color: var(--hueso-tenue);
}
.detalle {
  min-width: 0;
}
.volver {
  display: none;
}
.hogar {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.hogar p {
  margin: 0;
}
.aviso {
  max-width: 720px;
  color: var(--hueso-suave);
}
.aviso code {
  color: var(--hueso);
}
@media (max-width: 1000px) {
  .dos {
    gap: 28px;
  }
}
/* Estrecho: o la lista o la ficha. */
@media (max-width: 760px) {
  .dos {
    grid-template-columns: minmax(0, 1fr);
  }
  .personas.viendo :is(.titulo, .lista, .hogar),
  .personas:not(.viendo) .detalle {
    display: none;
  }
  .volver {
    display: inline-flex;
    margin-bottom: 20px;
  }
  .acciones > * {
    flex: 1;
  }
}
</style>
