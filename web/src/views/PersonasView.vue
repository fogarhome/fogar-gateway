<script setup lang="ts">
import { computed, nextTick, onMounted, ref, shallowRef } from 'vue'
import { createUser, deleteUser, getConversationAgents, getHome, listClients, listUsers, updateHome, updateUser } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { ClientResponse, Home, UserRole, UserRow } from '@/api/types'
import AgentesPersona from '@/components/AgentesPersona.vue'
import AvisosEn from '@/components/AvisosEn.vue'
import FgBoton from '@/components/FgBoton.vue'
import FgCampo from '@/components/FgCampo.vue'
import FgEstado from '@/components/FgEstado.vue'
import { opcionAvisos } from '@/lib/notifyDevice'
import { toast } from '@/lib/toasts'
import { useSessionStore } from '@/stores/session'

// Las personas de casa (4.0). Solo dueños y administradores llegan aquí; un administrador no
// toca a un dueño (el gateway lo impide: 403 owner_only) y siempre queda un dueño (409 last_owner).
const session = useSessionStore()
const items = shallowRef<UserRow[]>([])
const home = shallowRef<Home | null>(null)
// Los aparatos del hogar, para elegir dónde suenan sus avisos: aparte, un fallo aquí no tumba Personas.
const aparatos = shallowRef<ClientResponse[] | null>(null)
const aparatosError = ref(false)
const loaded = ref(false)
const error = ref<string | null>(null)
const ocupado = ref<string | null>(null)

const ROLES: Record<UserRole, string> = { owner: 'Dueño', admin: 'Administrador', member: 'Miembro' }
const soyDueno = computed(() => session.user?.role === 'owner')

const MOTIVOS: Record<string, string> = {
  last_owner: 'Es el último dueño: el hogar siempre tiene uno. Haz dueño a otra persona antes.',
  owner_only: 'Eso solo lo puede hacer un dueño.',
  username_taken: 'Ese nombre de usuario ya existe.',
  agents_not_yours: 'Solo puedes dar agentes que tú tengas.',
  beyond_you: 'Puede usar agentes que tú no tienes en este aparato: que lo haga un dueño u otro administrador.',
  own_role: 'Tu propio rol lo cambia otra persona.',
  own_agents: 'Tus propios agentes los cambia otro administrador o el dueño.',
  agent_required: 'Tiene los agentes limitados y no tiene ninguno asignado. Elígelo en «Agentes».',
  agent_not_allowed: 'El agente que la atiende tiene que ser uno de los que puede usar.',
  owner_has_all_agents: 'Un dueño los tiene todos: no se le puede limitar.',
  user_changed: 'Alguien acaba de cambiar a esta persona. Mira cómo ha quedado y prueba otra vez.',
}
const motivo = (e: unknown) => (e instanceof ApiError && MOTIVOS[e.message]) || 'Prueba otra vez.'

async function cargar(): Promise<void> {
  try {
    ;[items.value, home.value] = await Promise.all([listUsers(), getHome()])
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
onMounted(() => {
  void cargar()
  void cargarAgentes()
  void cargarAparatos()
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
// Un administrador no puede tocar a un dueño ni a quien usa agentes que él no: sus controles no se enseñan.
const misAgentes = computed(() => items.value.find((u) => u.id === session.user?.id)?.allowed_agents ?? null)
const puedeMas = (u: UserRow) =>
  misAgentes.value !== null && (u.allowed_agents === null || u.allowed_agents.some((a) => !misAgentes.value!.includes(a)))
const tocable = (u: UserRow) => soyDueno.value || (u.role !== 'owner' && !puedeMas(u))
// A un administrador solo lo quita un dueño.
const quitable = (u: UserRow) => soyDueno.value || u.role !== 'admin'

async function cambiar(u: UserRow, cambio: Parameters<typeof updateUser>[1], hecho: string): Promise<boolean> {
  ocupado.value = u.id
  try {
    await updateUser(u.id, cambio)
    toast('ok', hecho)
    await cargar()
    return true
  } catch (e) {
    toast('bad', 'No he podido cambiarlo', motivo(e))
    return false
  } finally {
    ocupado.value = null
  }
}

// Los agentes de alguien: se editan bajo su fila. Un dueño los tiene todos.
const editando = ref<string | null>(null)
const susAgentes = ref<string[] | null | undefined>(null)
const suAgente = ref<string | null>(null)
const rolNuevo = ref<UserRole | null>(null) // un dueño que va a dejar de serlo: se guarda con sus agentes
const susPrevios = ref<string[]>([]) // como al abrir: lo que se guarda es siempre lo que se ve
const agentesError = ref<string | null>(null)
const SIN_AGENTES = 'Marca al menos un agente.'
const ELIGE = 'Elige qué agentes puede usar.'

function editarAgentes(u: UserRow): void {
  editando.value = editando.value === u.id ? null : u.id
  rolNuevo.value = null
  if (!agentesMios.value?.length) void cargarAgentes()
  susAgentes.value = u.allowed_agents
  susPrevios.value = u.allowed_agents ?? []
  suAgente.value = u.agent
  agentesError.value = null
}
async function guardarAgentes(u: UserRow): Promise<void> {
  const lista = susAgentes.value
  agentesError.value = lista === undefined ? ELIGE : lista && !lista.length ? SIN_AGENTES : null
  if (lista === undefined || agentesError.value) return
  const cambio = {
    ...(rolNuevo.value ? { role: rolNuevo.value } : {}),
    ...(lista ? { allowed_agents: lista, agent: suAgente.value } : { allowed_agents: null }),
  }
  if (await cambiar(u, cambio, `Agentes de «${u.display_name}» guardados`)) cerrarAgentes(u)
}
// Al cerrar, el foco vuelve al botón que lo abrió.
function cerrarAgentes(u: UserRow): void {
  editando.value = null
  rolNuevo.value = null
  void nextTick(() => (document.getElementById(`agentes-${u.id}`) ?? document.getElementById(`rol-${u.id}`))?.focus())
}
function cambiarRol(u: UserRow, role: UserRole): void {
  if (u.role !== 'owner') {
    void cambiar(u, { role }, 'Rol cambiado')
    return
  }
  // Un dueño los tenía todos: al dejar de serlo se eligen, y se guarda todo junto.
  if (role === 'owner') return cerrarAgentes(u)
  if (rolNuevo.value === null || editando.value !== u.id) {
    editando.value = null
    editarAgentes(u)
    susAgentes.value = undefined
  }
  rolNuevo.value = role
}
const puedeUsar = (u: UserRow) =>
  u.allowed_agents === null ? 'puede usar todos' : u.allowed_agents.length ? `solo ${u.allowed_agents.join(', ')}` : 'no puede usar ninguno'

async function borrar(u: UserRow): Promise<void> {
  const texto =
    `¿Borrar a «${u.display_name}»? Se van sus dispositivos y sus conversaciones privadas del gateway ` +
    '(en OpenClaw quedan hasta que limpies su agente).'
  if (!window.confirm(texto)) return
  ocupado.value = u.id
  try {
    await deleteUser(u.id)
    toast('ok', `«${u.display_name}» borrado`)
    await cargar()
  } catch (e) {
    toast('bad', 'No he podido borrarlo', motivo(e))
  } finally {
    ocupado.value = null
  }
}

// Alta.
const nueva = ref(false)
const usuario = ref('')
const nombre = ref('')
const clave = ref('')
const rol = ref<UserRole>('member')
const nuevosAgentes = ref<string[] | null | undefined>(undefined)
const nuevoAgente = ref<string | null>(null)
const altaError = ref<string | null>(null)
const altaAgentesError = ref<string | null>(null)
const creando = ref(false)

async function crear(): Promise<void> {
  if (creando.value) return
  if (!usuario.value.trim() || clave.value.length < 8) {
    altaError.value = 'Pon un usuario y una contraseña de 8 caracteres o más.'
    return
  }
  altaError.value = null
  const agentes = rol.value === 'owner' ? null : nuevosAgentes.value
  altaAgentesError.value =
    agentes === undefined ? ELIGE : agentes && !agentes.length ? SIN_AGENTES : null
  if (agentes === undefined || altaAgentesError.value) return
  creando.value = true
  try {
    const u = await createUser({
      username: usuario.value.trim(),
      display_name: nombre.value.trim() || usuario.value.trim(),
      password: clave.value,
      role: rol.value,
      allowed_agents: agentes,
      ...(agentes ? { agent: nuevoAgente.value } : {}),
    })
    toast('ok', `«${u.display_name}» ya puede entrar`, `Con el usuario «${u.username}» y la contraseña que le has puesto.`)
    usuario.value = nombre.value = clave.value = ''
    rol.value = 'member'
    nuevosAgentes.value = undefined
    nuevoAgente.value = null
    nueva.value = false
    await cargar()
  } catch (e) {
    altaError.value =
      e instanceof ApiError && e.kind === 'invalid'
        ? 'El usuario solo admite letras, cifras, punto, guion y guion bajo.'
        : motivo(e)
  } finally {
    creando.value = false
  }
}
</script>

<template>
  <div class="personas">
    <header class="titulo">
      <div class="texto">
        <h1 class="fg-h1">Personas</h1>
        <p class="fg-sub">
          Cada una entra con su cuenta. Lo que habla desde sus dispositivos es suyo; lo que se habla desde la tele o los
          altavoces es del hogar.
        </p>
      </div>
      <FgBoton variante="principal" icono="mas" :disabled="nueva" @click="nueva = true">Añadir una persona</FgBoton>
    </header>

    <form v-if="nueva" class="alta" novalidate @submit.prevent="crear">
      <FgCampo v-model="usuario" etiqueta="Usuario" autocomplete="off" />
      <FgCampo v-model="nombre" etiqueta="Nombre" pista="Como se verá en la web." />
      <FgCampo v-model="clave" etiqueta="Contraseña" type="password" autocomplete="new-password" pista="8 caracteres o más. Díselo en persona." :error="altaError" />
      <label class="rol">
        <span>Rol</span>
        <select v-model="rol">
          <option value="member">Miembro: lo suyo y lo común</option>
          <option value="admin">Administrador: el hogar entero</option>
          <option v-if="soyDueno" value="owner">Dueño</option>
        </select>
      </label>
      <AgentesPersona
        v-if="rol !== 'owner'"
        v-model:agentes="nuevosAgentes"
        v-model:atiende="nuevoAgente"
        class="ancho"
        :disponibles="agentesMios"
        :error="altaAgentesError"
      />
      <div class="botones">
        <FgBoton type="submit" variante="principal" :ocupado="creando">Dar de alta</FgBoton>
        <FgBoton @click="nueva = false">Cancelar</FgBoton>
      </div>
    </form>

    <p v-if="error" class="fg-meta">{{ error }}</p>
    <div v-else-if="items.length" class="fg-scroll">
      <!-- Los role mantienen la tabla para el lector cuando en el móvil cada fila pasa a rejilla. -->
      <table class="fg-tabla" role="table">
        <thead role="rowgroup">
          <tr role="row">
            <th role="columnheader">Persona</th>
            <th role="columnheader">Rol</th>
            <th role="columnheader" >Agente</th>
            <th role="columnheader">Estado</th>
            <th role="columnheader"><span class="fg-solo-lector">Acciones</span></th>
          </tr>
        </thead>
        <tbody role="rowgroup">
          <template v-for="u in items" :key="u.id">
          <tr role="row">
            <td role="cell">
              {{ u.display_name }} <span class="fg-tenue">· {{ u.username }}</span>
            </td>
            <td role="cell">
              <select
                v-if="tocable(u) && quitable(u) && u.id !== session.user?.id"
                :id="`rol-${u.id}`"
                :value="editando === u.id && rolNuevo ? rolNuevo : u.role"
                :aria-label="`Rol de ${u.display_name}`"
                :disabled="ocupado === u.id"
                @change="cambiarRol(u, ($event.target as HTMLSelectElement).value as UserRole)"
              >
                <option value="member">{{ ROLES.member }}</option>
                <option value="admin">{{ ROLES.admin }}</option>
                <option v-if="soyDueno" value="owner">{{ ROLES.owner }}</option>
              </select>
              <span v-else>{{ ROLES[u.role] }}</span>
            </td>
            <td role="cell" class="agente">
              {{ u.effective_agent ?? '?' }}<span v-if="u.agent_shared" class="fg-tenue"> · compartido</span>
              <span class="fg-tenue puede">{{ puedeUsar(u) }}</span>
            </td>
            <td role="cell" class="estado">
              <FgEstado v-if="u.is_active" tono="ok" texto="Activa" callado />
              <span v-else class="fg-tenue">Desactivada</span>
            </td>
            <td role="cell" class="accion">
              <template v-if="tocable(u) && u.id !== session.user?.id">
                <FgBoton
                  v-if="u.role !== 'owner'"
                  :id="`agentes-${u.id}`"
                  tam="sm"
                  :aria-expanded="editando === u.id"
                  :aria-label="`Agentes de ${u.display_name}`"
                  @click="editarAgentes(u)"
                >
                  Agentes
                </FgBoton>
                <FgBoton
                  v-if="quitable(u) || !u.is_active"
                  tam="sm"
                  :ocupado="ocupado === u.id"
                  @click="cambiar(u, { is_active: !u.is_active }, u.is_active ? 'Desactivada: sus dispositivos se han desconectado' : 'Activada')"
                >
                  {{ u.is_active ? 'Desactivar' : 'Activar' }}
                </FgBoton>
                <FgBoton v-if="quitable(u)" tam="sm" :disabled="ocupado === u.id" @click="borrar(u)">Borrar</FgBoton>
              </template>
            </td>
          </tr>
          <tr v-if="editando === u.id && (u.role !== 'owner' || rolNuevo)" role="row" class="edicion">
            <td role="cell" colspan="5">
              <form :aria-label="`Agentes de ${u.display_name}`" @submit.prevent="guardarAgentes(u)">
                <p v-if="rolNuevo" role="status">
                  {{ u.display_name }} dejará el rol de dueño. Elige qué agentes puede usar y guarda.
                </p>
                <AgentesPersona
                  v-model:agentes="susAgentes"
                  v-model:atiende="suAgente"
                  :disponibles="agentesMios"
                  :previos="susPrevios"
                  :error="agentesError"
                />
                <p class="fg-meta">
                  Con «Solo estos» deja de ver las conversaciones comunes de los demás agentes. Las suyas las sigue leyendo.
                </p>
                <div class="botones">
                  <FgBoton type="submit" variante="principal" tam="sm" :ocupado="ocupado === u.id">Guardar</FgBoton>
                  <FgBoton tam="sm" @click="cerrarAgentes(u)">Cancelar</FgBoton>
                </div>
              </form>
            </td>
          </tr>
          </template>
        </tbody>
      </table>
    </div>
    <p v-else-if="loaded" class="fg-meta">Todavía no hay nadie.</p>

    <p v-if="compartido" class="aviso">
      Las personas con el agente «compartido» hablan con el mismo agente de OpenClaw: su memoria es común aunque las
      conversaciones sean privadas, y puede contar en un sitio algo dicho en otro. Para separarlos, dale a cada una su
      agente (<code>fogar-gw users edit REF --agent AGENT</code>).
    </p>
    <p v-if="home" class="fg-meta">Lo común lo atiende «{{ home.agent ?? 'el agente por defecto' }}».</p>
    <p v-if="home && aparatosError" class="fg-meta">
      No pude leer los aparatos del hogar para elegir dónde suenan sus avisos.
    </p>
    <AvisosEn
      v-else-if="home && aparatos"
      etiqueta="Avisos del hogar en…"
      :opciones="opcionesAvisos"
      :elegido="home.notify_client_id ?? null"
      :guardar="guardarAvisos"
    />
  </div>
</template>

<style scoped>
.personas {
  display: flex;
  flex-direction: column;
  gap: 24px;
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
  max-width: 640px;
}
.alta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 16px;
  align-items: start;
  max-width: 960px;
}
.rol {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
/* Como el selector de agente de Conversaciones. */
select {
  height: 44px;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
}
td select {
  height: 36px;
}
.botones {
  display: flex;
  gap: 12px;
  align-items: center;
  grid-column: 1 / -1;
}
.ancho {
  grid-column: 1 / -1;
}
.puede {
  display: block;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.edicion form {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 4px 0 12px;
}
.edicion p {
  margin: 0;
}
.accion {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
}
/* Estrecho: cada persona en dos líneas (nombre y rol; estado y botones), sin cortar los botones. */
@media (max-width: 760px) {
  .fg-tabla,
  .fg-tabla tbody {
    display: block;
  }
  .fg-tabla thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .fg-tabla tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 10px 12px;
    padding: 13px 0;
    border-top: 1px solid var(--veta);
  }
  .fg-tabla td {
    padding: 0;
    border: 0;
  }
  .fg-tabla td:not(.accion) {
    display: block;
  }
  /* Qué agentes puede usar se ve también en el móvil. */
  .fg-tabla td.agente,
  .fg-tabla tr.edicion > td {
    display: block;
    grid-column: 1 / -1;
  }
  /* Tres botones no caben en media fila. */
  .fg-tabla td.accion {
    grid-column: 1 / -1;
    flex-wrap: wrap;
    justify-content: flex-start;
  }
  /* Sin botones ni nada que ver («Activa» solo se dice), la fila no deja una segunda línea vacía. */
  .fg-tabla td.accion:empty {
    display: none;
  }
  .fg-tabla td.estado:has(> .callado) {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
}
.aviso {
  margin: 0;
  max-width: 720px;
  color: var(--hueso-suave);
}
.aviso code {
  color: var(--hueso);
}
</style>
