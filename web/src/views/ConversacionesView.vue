<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useTemplateRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { createConversation, getConversationAgents } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { ConversationAgents } from '@/api/types'
import FgBoton from '@/components/FgBoton.vue'
import FgIcono from '@/components/FgIcono.vue'
import MenuConversacion from '@/components/MenuConversacion.vue'
import { conversationKind, conversationScope, conversationTitle } from '@/lib/conversations'
import { formatRelative } from '@/lib/format'
import { useConversationsStore } from '@/stores/conversations'
import { useEventsStore } from '@/stores/events'
import { useLiveStore } from '@/stores/live'

// Lo que puedes ver (4.0): las del hogar y las tuyas. Lo dicho y el título viven en OpenClaw.
const router = useRouter()
const route = useRoute()
const conversations = useConversationsStore()
const live = useLiveStore()
// «Respondiendo ahora» (5.0): las que tienen un turno en curso, por el /events de la pestaña.
const events = useEventsStore()
events.ensure()
// Archivar, desarchivar o eliminar desde otro aparato se ve al momento.
onBeforeUnmount(events.subscribe((e) => void (conversations.LIST_EVENTS.has(e.type) && conversations.refresh())))

// Las archivadas, en la misma pantalla (`?archivadas`): el botón de atrás vuelve a la lista.
const archivadas = computed(() => 'archivadas' in route.query)
const lista = computed(() => (archivadas.value ? conversations.archived : conversations.items))

let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  void conversations.refresh()
  timer = setInterval(() => document.visibilityState === 'visible' && void conversations.refresh(), 10_000)
})
onBeforeUnmount(() => clearInterval(timer))

// Filtro por aparato: los que tienen alguna conversación, por nombre.
const aparato = ref<string>('todos')
const aparatos = computed(() => {
  const m = new Map<string, { id: string; nombre: string; cuenta: number }>()
  for (const c of lista.value) {
    const a = m.get(c.client_id) ?? { id: c.client_id, nombre: c.client_name, cuenta: 0 }
    a.cuenta += 1
    m.set(c.client_id, a)
  }
  return [...m.values()].sort((a, b) => a.nombre.localeCompare(b.nombre, 'es'))
})
const filtro = computed(() => (aparatos.value.some((a) => a.id === aparato.value) ? aparato.value : 'todos'))

// Abierta ahora: alguna sesión viva está en ella.
const abiertas = computed(() => new Set((live.state?.sessions ?? []).flatMap((s) => (s.conversation ? [s.conversation.id] : []))))

const ahora = ref(new Date())
const reloj = setInterval(() => (ahora.value = new Date()), 30_000)
onBeforeUnmount(() => clearInterval(reloj))

const filas = computed(() =>
  lista.value
    .filter((c) => filtro.value === 'todos' || c.client_id === filtro.value)
    .map((c) => ({
      id: c.id,
      conv: c,
      eliminando: c.deleting || conversations.removing.has(c.id),
      titulo: conversationTitle(c, ahora.value),
      sinTitulo: !c.title?.trim(),
      clase: conversationKind(c.kind),
      ambito: conversationScope(c),
      aparato: c.client_name,
      agente: c.agent,
      cuando: c.last_turn_at ? formatRelative(c.last_turn_at, ahora.value) : 'Sin mensajes todavía',
      turnos: c.turn_count,
      abierta: abiertas.value.has(c.id),
      activa: events.active.has(c.id),
    })),
)

const titulo = computed(() => {
  if (archivadas.value) return 'Archivadas'
  const n = conversations.items.length
  if (!conversations.loaded) return 'Conversaciones'
  if (!n) return 'Todavía no se ha hablado con Fogar'
  return `${n} ${n === 1 ? 'conversación' : 'conversaciones'} en casa`
})

// Nueva conversación de este navegador (tuya): con el agente que se elija (por defecto, el que toque).
const nueva = ref(false)
const agentes = shallowRef<ConversationAgents | null>(null)
const agente = ref('')
const creando = ref(false)
const nuevaError = ref<string | null>(null)

async function abrirNueva(): Promise<void> {
  nueva.value = true
  nuevaError.value = null
  try {
    agentes.value = await getConversationAgents()
    agente.value = agentes.value.default ?? agentes.value.agents[0] ?? ''
  } catch (e) {
    agentes.value = null
    nuevaError.value = textoError(e)
  }
}
const opciones = computed(() => {
  const a = agentes.value
  if (!a) return []
  const lista = a.default && !a.agents.includes(a.default) ? [a.default, ...a.agents] : a.agents
  return lista.map((id) => ({ id, texto: id === a.default ? `${id} (por defecto)` : id }))
})

// La fila se va y su botón con ella: el foco pasa al título (después de que el diálogo devuelva el suyo).
const cabecera = useTemplateRef<HTMLElement>('cabecera')
const alQuitarFila = () => nextTick(() => cabecera.value?.focus({ preventScroll: true }))

// Clic derecho en una fila: su mismo menú, donde está el puntero. Sobre el enlace, el del navegador.
function alClicDerecho(e: MouseEvent): void {
  if ((e.target as Element).closest('a')) return
  const boton = (e.currentTarget as Element).querySelector<HTMLElement>('.mas button')
  if (!boton) return
  e.preventDefault()
  boton.dispatchEvent(new MouseEvent('click', { clientX: e.clientX, clientY: e.clientY }))
}

function textoError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.kind === 'unauthorized') return 'Tu sesión ya no vale: vuelve a entrar.'
    if (e.message === 'agent_not_ready') return 'Ese agente se está preparando. Vuelve a intentarlo en un momento.'
    if (e.message === 'agent_not_permitted') return 'Ese agente no está permitido para este navegador (sus agentes permitidos, en Clientes).'
    if (e.message === 'agent_not_available') return 'OpenClaw no tiene ese agente ahora.'
  }
  return 'No he podido hablar con el gateway. Prueba otra vez.'
}

async function empezar(): Promise<void> {
  if (creando.value) return
  creando.value = true
  nuevaError.value = null
  try {
    const elegido = agente.value && agente.value !== agentes.value?.default ? agente.value : null
    const c = await createConversation(elegido)
    conversations.add(c)
    nueva.value = false
    void router.push(`/conversaciones/${encodeURIComponent(c.id)}`)
  } catch (e) {
    nuevaError.value = textoError(e)
  } finally {
    creando.value = false
  }
}
</script>

<template>
  <div class="conversaciones">
    <header class="titulo">
      <div class="texto">
        <h1 ref="cabecera" tabindex="-1" class="fg-h1">{{ titulo }}</h1>
        <p v-if="archivadas" class="fg-sub">No salen en la lista, pero se pueden abrir y seguir.</p>
        <p v-else class="fg-sub">
          Las del hogar (la tele, los altavoces) y las tuyas. Puedes escribir en cualquiera: lo que digas aquí lo ven los demás aparatos que la tengan abierta.
        </p>
        <p v-if="!archivadas" class="fg-meta privacidad">
          La privacidad es dentro de Fogar: OpenClaw, su panel y sus otros canales (Telegram…) ven todas las conversaciones.
        </p>
      </div>
      <FgBoton v-if="!archivadas" variante="principal" icono="mas" :disabled="nueva" @click="abrirNueva">Nueva conversación</FgBoton>
    </header>

    <div class="cuerpo">
      <section aria-label="Lista de conversaciones" class="lista">
        <div v-if="aparatos.length > 1" class="fg-pestanas" role="tablist" aria-label="Filtrar por aparato">
          <button type="button" role="tab" :aria-selected="filtro === 'todos'" @click="aparato = 'todos'">
            Todas<small>{{ lista.length }}</small>
          </button>
          <button v-for="a in aparatos" :key="a.id" type="button" role="tab" :aria-selected="filtro === a.id" @click="aparato = a.id">
            {{ a.nombre }}<small>{{ a.cuenta }}</small>
          </button>
        </div>
        <p v-if="conversations.error && !lista.length" class="fg-meta">No pude leer las conversaciones: {{ conversations.error }}</p>
        <div v-else-if="filas.length" class="fg-scroll">
          <table class="fg-tabla">
            <thead>
              <tr>
                <th>Conversación</th>
                <th class="opcional">Aparato</th>
                <th class="opcional">Agente</th>
                <th>Última vez</th>
                <th class="num opcional">Turnos</th>
                <th><span class="fg-solo-lector">Acciones</span></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="f in filas" :key="f.id" :class="{ viva: f.abierta }" @contextmenu="alClicDerecho">
                <td>
                  <RouterLink :to="`/conversaciones/${encodeURIComponent(f.id)}`" class="nombre" :class="{ 'sin-titulo': f.sinTitulo }">{{ f.titulo }}</RouterLink>
                  <span class="fg-meta junto"> · {{ f.ambito }}</span>
                  <span v-if="f.activa" class="fg-meta junto"> · respondiendo ahora</span>
                  <span v-else-if="f.abierta" class="fg-meta junto"> · abierta ahora</span>
                  <span v-else-if="f.clase" class="fg-meta junto"> · {{ f.clase }}</span>
                </td>
                <td class="fg-suave opcional">{{ f.aparato }}</td>
                <td class="fg-tenue opcional">{{ f.agente }}</td>
                <td class="fg-tenue junto">{{ f.eliminando ? 'Eliminándose…' : f.cuando }}</td>
                <td class="num opcional">{{ f.turnos }}</td>
                <td class="mas"><MenuConversacion :conversacion="f.conv" :titulo="f.titulo" @actua="alQuitarFila" /></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else-if="archivadas && conversations.loaded" class="fg-meta">No hay conversaciones archivadas.</p>
        <p v-else-if="conversations.loaded" class="fg-meta">
          Aquí aparece cada conversación en cuanto alguien hable con Fogar: la tele, los altavoces, Home Assistant o tú desde aquí.
        </p>
        <RouterLink v-if="archivadas" to="/conversaciones" class="ir"><FgIcono nombre="izquierda" :tam="16" />Volver a las conversaciones</RouterLink>
        <RouterLink v-else-if="conversations.loaded" to="/conversaciones?archivadas" class="ir">
          <FgIcono nombre="archivar" />Archivadas <span v-if="conversations.archived.length" class="fg-tenue">{{ conversations.archived.length }}</span>
        </RouterLink>
        <p class="fg-meta">Sin título: OpenClaw todavía no le ha puesto uno, o ahora no responde.</p>
      </section>

      <aside v-if="nueva && !archivadas" class="lado">
        <form class="nueva" novalidate @submit.prevent="empezar">
          <h2 class="fg-h2">Nueva conversación</h2>
          <p class="fg-suave">Será tuya: solo tú la ves. Se queda con el agente que elijas.</p>
          <div v-if="opciones.length" class="campo">
            <label for="nueva-agente">Agente</label>
            <select id="nueva-agente" v-model="agente">
              <option v-for="o in opciones" :key="o.id" :value="o.id">{{ o.texto }}</option>
            </select>
          </div>
          <p v-else-if="agentes" class="error" role="alert">
            Ahora no hay ningún agente con el que empezar: OpenClaw no ha dado su lista y a este navegador no le toca ninguno por defecto. Revisa sus
            agentes permitidos en Clientes.
          </p>
          <p v-else-if="!nuevaError" class="fg-meta">Cargando agentes…</p>
          <p v-if="nuevaError" class="error" role="alert">{{ nuevaError }}</p>
          <div class="acciones">
            <FgBoton type="submit" variante="principal" :ocupado="creando" :disabled="!opciones.length">Empezar</FgBoton>
            <FgBoton @click="nueva = false">Cancelar</FgBoton>
          </div>
        </form>
      </aside>
    </div>
  </div>
</template>

<style scoped>
h1:focus {
  outline: none; /* solo recoge el foco de la fila que se fue */
}
.conversaciones {
  display: flex;
  flex-direction: column;
  gap: 32px;
}
.titulo {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
}
.titulo .texto {
  flex: 1 1 420px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cuerpo {
  display: flex;
  flex-wrap: wrap;
  gap: 32px;
  align-items: flex-start;
}
.lista {
  flex: 3 1 540px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.nombre {
  font-weight: 600;
}
.junto {
  white-space: nowrap;
}
.sin-titulo {
  font-weight: 500;
  color: var(--hueso-suave);
}
.fg-tabla .mas {
  width: 52px;
  padding: 0 4px;
  text-align: right;
}
.ir {
  display: inline-flex;
  align-items: center;
  align-self: flex-start;
  gap: 8px;
  min-height: 44px;
  color: var(--hueso-suave);
}
.ir:hover {
  color: var(--hueso);
}
.lado {
  flex: 2 1 340px;
  min-width: 0;
}
.nueva {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 22px;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.nueva p {
  margin: 0;
}
.campo {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.campo label {
  font-size: 14px;
  font-weight: 550;
}
.campo select {
  height: 44px;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
}
.error {
  font-size: 14px;
}
.error::before {
  content: '';
  display: inline-block;
  width: 12px;
  height: 11px;
  margin-right: 7px;
  vertical-align: -1px;
  background: var(--error);
  clip-path: polygon(50% 0, 100% 100%, 0 100%);
}
.acciones {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
@media (max-width: 760px) {
  .titulo :deep(.boton) {
    flex: 1 1 auto;
  }
  .lado {
    order: -1;
  }
}
</style>
