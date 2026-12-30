<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useTemplateRef } from 'vue'
import { getAgentsExecution, getConversationAgents, getHome, listAgents, listClients, listRoles, listUsers, updateHome } from '@/api/admin'
import type { AgentExecution, ClientResponse, Home, OwnAgent, Roles, UserRow } from '@/api/types'
import AvisosEn from '@/components/AvisosEn.vue'
import FgBoton from '@/components/FgBoton.vue'
import FichaBaja from '@/components/FichaBaja.vue'
import FichaPersona from '@/components/FichaPersona.vue'
import FichaRol from '@/components/FichaRol.vue'
import { enMarcha } from '@/lib/agentePropio'
import { nombrador } from '@/lib/agentes'
import { seBorra } from '@/lib/baja'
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
// Una tele del hogar (o no se sabe): su mando no va con la cuenta de nadie, así que retirar a alguien no lo quita.
const hayTele = computed(() => aparatos.value === null || aparatos.value.some((a) => a.client_type === 'screen' && !a.user_id))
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
// Cómo se llama cada agente. Sin permiso o sin OpenClaw queda su id.
const nombrar = shallowRef(nombrador([]))
async function cargarNombres(): Promise<void> {
  if (!session.can('agents')) return
  try {
    nombrar.value = nombrador(await listAgents())
  } catch {
    // se queda con lo que hubiera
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
// Quien está de baja ya no cuenta para nada: solo sale en su grupo, para recuperarla.
const presentes = computed(() => items.value.filter((u) => !u.purge_at))
const fuera = computed(() => items.value.filter((u) => u.purge_at))
const grupos = computed(() => {
  const conocidos = new Set(datos.value.roles.map((r) => r.id))
  const sueltas = presentes.value.filter((u) => !conocidos.has(rolDe(u)))
  return datos.value.roles.map((r) => ({
    rol: r,
    gente: [...presentes.value.filter((u) => rolDe(u) === r.id), ...(r.id === 'member' ? sueltas : [])],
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
  const abierta = vez.value
  void cargarNombres()
  await Promise.all([cargar(), cargarAparatos()])
  if (vez.value === abierta) abrir({ que, id }) // si no, ya está en otra ficha o en la lista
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
  void cargarNombres()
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
const compartido = computed(() => presentes.value.some((u) => u.agent_shared))
// Mientras se prepara (o se quita) el agente de alguien, se mira cada poco cómo va.
const reloj = window.setInterval(async () => {
  if (!items.value.some((u) => enMarcha(u.own_agent, u.purge_at))) return
  try {
    items.value = await listUsers()
  } catch {
    // la próxima vez
  }
}, 2000)
onBeforeUnmount(() => window.clearInterval(reloj))
const notaPropio = (a: OwnAgent) => (a.state === 'ready' ? 'Agente propio' : a.reason ? 'Su agente necesita atención' : 'Preparando su agente…')
const nota = (u: UserRow) =>
  !u.is_active ? 'Desactivada' : u.own_agent ? notaPropio(u.own_agent) : u.allowed_agents === null ? 'Todos los agentes' : u.allowed_agents.map(nombrar.value).join(', ') || 'Ningún agente'
</script>

<template>
  <div class="partida" :class="{ viendo }">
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
            <button type="button" class="entrada rol" :aria-current="actual('rol', g.rol.id)" @click="abrir({ que: 'rol', id: g.rol.id })">
              {{ g.rol.name }}<small>Permisos</small>
            </button>
          </h2>
          <ul>
            <li v-for="u in g.gente" :key="u.id">
              <button type="button" class="entrada persona" :aria-current="actual('persona', u.id)" @click="abrir({ que: 'persona', id: u.id })">
                <b>{{ u.display_name }}</b><small>{{ nota(u) }}</small>
              </button>
            </li>
            <li v-if="!g.gente.length" class="vacio">Nadie todavía</li>
          </ul>
        </section>
        <section v-if="fuera.length">
          <h2 class="de-baja">De baja</h2>
          <ul>
            <li v-for="u in fuera" :key="u.id">
              <button type="button" class="entrada persona se-va" :aria-current="actual('persona', u.id)" @click="abrir({ que: 'persona', id: u.id })">
                <b>{{ u.display_name }}</b><small>{{ seBorra(u.purge_at!) }}</small>
              </button>
            </li>
          </ul>
        </section>
      </div>
      <div ref="detalle" class="detalle">
        <FgBoton class="volver" tam="sm" @click="volver">‹ Personas</FgBoton>
        <FichaBaja
          v-if="elegido?.que === 'persona' && persona?.purge_at"
          :key="`b${vez}`"
          v-model:sucio="sucio"
          :yo="yo"
          :persona="persona"
          :nombrar="nombrar"
          @guardado="guardado('persona', $event)"
          @cambiado="cargar"
        />
        <FichaPersona
          v-else-if="elegido?.que === 'persona' && (persona || !elegido.id)"
          :key="`p${vez}`"
          v-model:sucio="sucio"
          :yo="yo"
          :persona="persona"
          :rol-inicial="elegido.rol"
          :agentes="agentesMios"
          :ejecucion="ejecucion.find((e) => e.agent === persona?.effective_agent)"
          :aparatos="aparatos && aparatos.filter((a) => a.user_id === persona?.id)"
          :nombrar="nombrar"
          :hay-tele="hayTele"
          @guardado="guardado('persona', $event)"
          @cambiado="cargar(), cargarAparatos()"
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
          :gente="presentes"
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
      <p class="fg-meta">Lo común lo atiende «{{ home.agent ? nombrar(home.agent) : 'el agente por defecto' }}».</p>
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

<style scoped src="../components/partida.css"></style>
<style scoped>
.lista ul {
  margin-left: 12px;
  padding-left: 6px;
  border-left: 1px solid var(--veta);
}
.rol {
  min-height: 44px;
  font-size: 15px;
  font-weight: 600;
}
.de-baja {
  padding: 11px 12px;
  font: 600 15px/1.4 var(--font-texto);
}
.se-va {
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 2px;
}
.lista small {
  overflow-wrap: break-word; /* con un nombre muy largo al lado, no parte la nota por la mitad */
  text-align: right;
}
.lista .se-va small {
  text-align: left;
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
@media (max-width: 760px) {
  .viendo .hogar {
    display: none;
  }
}
</style>
