<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, useTemplateRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  answerApproval,
  cancelTurn,
  getApprovals,
  getConversationLive,
  getConversationMessages,
  postMessage,
  withdrawMessage,
} from '@/api/admin'
import { ApiError } from '@/api/http'
import type { ConversationMessages } from '@/api/types'
import AdjuntosMensaje from '@/components/AdjuntosMensaje.vue'
import ApprovalCard from '@/components/ApprovalCard.vue'
import ApprovalReceipt from '@/components/ApprovalReceipt.vue'
import FgBoton from '@/components/FgBoton.vue'
import FgEstado from '@/components/FgEstado.vue'
import FgIcono from '@/components/FgIcono.vue'
import FichaArchivo from '@/components/FichaArchivo.vue'
import MenuConversacion from '@/components/MenuConversacion.vue'
import MensajeConversacion from '@/components/MensajeConversacion.vue'
import MensajeVivo from '@/components/MensajeVivo.vue'
import { isOpen, type Approval } from '@/lib/approvals'
import { ACCEPT, createDraft, type DraftFile, formatSize, LIMITS } from '@/lib/attachments'
import { createChatSession, type ChatSession } from '@/lib/chatSession'
import { conversationTitle, historyAuthor } from '@/lib/conversations'
import { formatClock, formatRelative } from '@/lib/format'
import { toast } from '@/lib/toasts'
import { historyRows } from '@/lib/toolStack'
import { useConversationsStore } from '@/stores/conversations'
import { useEventsStore } from '@/stores/events'
import { useSessionStore } from '@/stores/session'

// Una conversación: lo que se dijo (de OpenClaw) y el chat en vivo por /events (5.0). Se escribe en
// cualquiera que este navegador pueda ver: varios aparatos comparten la misma conversación (C3).
const route = useRoute()
const router = useRouter()
const conversations = useConversationsStore()
const session = useSessionStore()
const events = useEventsStore()

const id = computed(() => String(route.params.id ?? ''))
const conv = computed(() => conversations.byId.get(id.value) ?? null)
const escribible = computed(() => !!session.token)
const texto = ref('')
const borrador = createDraft()

// Lo dicho hasta ahora.
const historia = shallowRef<ConversationMessages | null>(null)
const historiaError = ref<string | null>(null)
const cargando = ref(false)
let peticiones = 0
async function cargarHistoria(limit = 200): Promise<void> {
  const pedida = id.value // si cambias de conversación mientras llega, esta respuesta ya no vale
  const mia = ++peticiones // ni si se pidió otra después (las claves del chat pueden ser ya otras)
  cargando.value = true
  // Lo terminado antes de pedir ya vendrá en lo leído; lo que termine mientras llega, no.
  const terminadas = chat.value?.state.log.endedKeys() ?? []
  try {
    const leida = await getConversationMessages(pedida, limit)
    if (pedida !== id.value || mia !== peticiones) return
    historia.value = leida
    historiaError.value = null
    // Lo terminado en vivo ya viene en lo leído: que no salga dos veces.
    chat.value?.historyReloaded(terminadas)
  } catch (e) {
    if (pedida !== id.value || mia !== peticiones) return
    historia.value = null
    if (e instanceof ApiError && e.status === 503) historiaError.value = 'OpenClaw no responde: ahora no puedo leer lo que se dijo.'
    else if (e instanceof ApiError && e.status === 502) historiaError.value = 'OpenClaw no ha querido dar lo que se dijo en esta conversación.'
    else if (e instanceof ApiError && e.kind === 'not-found') historiaError.value = 'Esta conversación ya no existe.'
    else historiaError.value = 'No llego al gateway.'
  } finally {
    if (pedida === id.value && mia === peticiones) cargando.value = false
  }
}

// El chat en vivo: el estado al entrar y lo que llega por el /events de la pestaña.
const chat = shallowRef<ChatSession | null>(null)
function cerrarChat(): void {
  chat.value?.dispose()
  chat.value = null
}
function abrirChat(): void {
  if (chat.value || !escribible.value) return
  events.ensure()
  chat.value = createChatSession(id.value, {
    subscribe: events.subscribe,
    streamState: () => events.connection,
    getLive: getConversationLive,
    postMessage,
    cancelTurn,
    withdrawMessage,
    getApprovals,
    answerApproval,
  })
  chat.value.start()
}
// Un `resync`: lo perdido ya no está en el gateway; se vuelve a leer lo dicho.
watch(
  () => chat.value?.state.epoch,
  (nuevo, antes) => nuevo !== undefined && antes !== undefined && nuevo !== antes && void cargarHistoria(),
)

watch(
  id,
  (nuevo) => {
    cerrarChat()
    historia.value = null
    historiaError.value = null
    texto.value = ''
    borrador.files = []
    if (!nuevo) return
    abrirChat() // antes de leer: así lo que termine mientras llega la lectura se ve y no se pierde
    void cargarHistoria()
    if (!conversations.byId.has(nuevo)) void conversations.refresh()
  },
  { immediate: true },
)
watch(escribible, (si) => si && abrirChat(), { immediate: true })
onBeforeUnmount(cerrarChat)

const salir = () => void router.push('/conversaciones')
onBeforeUnmount(
  events.subscribe((e) => {
    if (conversations.LIST_EVENTS.has(e.type)) void conversations.refresh()
    // La eliminaron desde otro sitio (si fue desde aquí, ya se había salido).
    if (e.type !== 'conversation_deleted' || e.conversation !== id.value) return
    if (!conversations.removing.has(id.value)) toast('warn', `Han eliminado «${titulo.value}»`)
    void router.replace('/conversaciones')
  }),
)

async function reintentar(): Promise<void> {
  events.ensure() // un /events parado (401/403) no vuelve solo: se reabre
  chat.value?.reconnect()
  await cargarHistoria()
}

const ahora = ref(new Date())
const reloj = setInterval(() => (ahora.value = new Date()), 30_000)
onBeforeUnmount(() => clearInterval(reloj))

const titulo = computed(() => (conv.value ? conversationTitle(conv.value, ahora.value) : 'Conversación'))
const meta = computed(() => {
  const c = conv.value
  if (!c) return ''
  // The list is only re-read when a turn ends: what is live here wins over it.
  const cuando = turnoAbierto.value
    ? 'hablando ahora'
    : c.last_turn_at
      ? `habló ${formatRelative(c.last_turn_at, ahora.value)}`
      : vivos.value.length
        ? 'habló ahora mismo'
        : 'sin mensajes todavía'
  return `${c.client_name} · agente ${c.agent} · ${cuando}${c.archived ? ' · archivada' : ''}`
})

const pasados = computed(() =>
  (historia.value?.messages ?? []).map((m, i) => {
    const pasos = m.role === 'assistant' ? historyRows(m.steps) : []
    return {
      key: `h-${i}`,
      archivos: m.id && m.attachments?.length ? { conversacion: id.value, mensaje: m.id, adjuntos: m.attachments } : null,
      props: {
        quien: historyAuthor(m.role, conv.value, session.user?.id),
        propio: m.role === 'user',
        texto: m.text,
        adjuntos: m.attachments?.length,
        hora: m.timestamp ? formatClock(m.timestamp, ahora.value) : null,
        pila: pasos.length ? { rows: pasos, modo: 'history' as const } : null,
      },
    }
  }),
)
// Las líneas en vivo, tal cual: cada MensajeVivo calcula lo suyo.
const vivos = computed(() => chat.value?.state.log.lines ?? [])
// One sentence for the screen reader when a turn ends (tool-stack.md §4), ~60 ms after its
// `turn_end`, in one region outside `.vivos`; nothing during the turn.
const avisoFin = ref('')
const avisoFinN = ref(0)
let avisoTimer: ReturnType<typeof setTimeout> | undefined
watch(
  () => chat.value?.state.log.announced ?? 0,
  (n, antes) => {
    if (!n || n === antes) return
    const texto = chat.value!.state.log.announcement
    clearTimeout(avisoTimer)
    avisoTimer = setTimeout(() => {
      avisoFin.value = texto
      avisoFinN.value += 1
      avisoTimer = setTimeout(() => (avisoFin.value = ''), 5000)
    }, 60)
  },
)
onBeforeUnmount(() => clearTimeout(avisoTimer))
const vacia = computed(() => historia.value && !pasados.value.length && !vivos.value.length)

// Approvals (§20): their cards, one live region for what changes, and a one-second clock only while
// one is pending (for the countdown).
const aprobaciones = computed(() => chat.value?.state.approvals.items ?? [])
const avisoAprobacion = computed(() => chat.value?.state.approvals.announcement ?? '')
const avisoN = computed(() => chat.value?.state.approvals.announced ?? 0)
const segundo = ref(Date.now())
// Waiting for an answer: docked above the message box, the one that expires first on top.
const enEspera = computed(() =>
  aprobaciones.value.filter((a) => isOpen(a, segundo.value)).sort((x, y) => x.expiresAt - y.expiresAt),
)
// Only those still in time: a lost `approval_resolved` does not keep the clock alive.
const hayPendientes = computed(() => enEspera.value.length > 0)
const verTodas = ref(false)
watch(hayPendientes, (si) => !si && (verTodas.value = false))
const enDock = computed(() => (verTodas.value ? enEspera.value : enEspera.value.slice(0, 1)))
// Answered (or lapsed): one line in the history, under the line it hangs from.
const recibos = computed(() => {
  const porLinea = new Map<string, Approval[]>()
  const sueltos: Approval[] = []
  const claves = new Set(vivos.value.map((l) => l.key))
  // Resolved during its turn: a row of that turn's stack, not a receipt.
  const enPila = new Set(vivos.value.flatMap((l) => (l.steps ?? []).flatMap((r) => (r.kind === 'approval' ? [r.id] : []))))
  for (const a of aprobaciones.value) {
    if (isOpen(a, segundo.value) || enPila.has(a.id)) continue
    if (a.anchor && claves.has(a.anchor)) porLinea.set(a.anchor, [...(porLinea.get(a.anchor) ?? []), a])
    else sueltos.push(a) // pending on entering, or its line was folded into what was said
  }
  return { porLinea, sueltos }
})
let tic: ReturnType<typeof setInterval> | undefined
watch(
  hayPendientes,
  (si) => {
    clearInterval(tic)
    tic = undefined
    if (si) {
      segundo.value = Date.now()
      tic = setInterval(() => (segundo.value = Date.now()), 1000)
    }
  },
  { immediate: true },
)
onBeforeUnmount(() => clearInterval(tic))

// Estado del chat en una línea, y lo que se puede hacer.
const estado = computed(() => chat.value?.state ?? null)
const lineaEstado = computed<{ tono: 'ok' | 'warn' | 'off'; texto: string } | null>(() => {
  const s = estado.value
  if (!s) return null
  if (s.notice) return { tono: 'warn', texto: s.notice }
  if (s.connection === 'ready') return { tono: 'ok', texto: 'En vivo' }
  if (s.connection === 'connecting') return { tono: 'off', texto: 'Conectando…' }
  if (s.connection === 'reconnecting') return { tono: 'warn', texto: 'Se cortó la conexión. Reconectando…' }
  return null
})
const turnoAbierto = computed(() => estado.value?.log.turnOpen ?? false)
// Al acabar un turno, la cabecera («habló hace…») y el título de OpenClaw se vuelven a leer.
watch(turnoAbierto, (abierto, antes) => antes && !abierto && void conversations.refresh())
const puedeEscribir = computed(() => estado.value?.connection === 'ready' && !estado.value.sending)
const primeroEnCola = computed(() => estado.value?.log.pending[0]?.key ?? null)

const sePuedeEnviar = computed(() => puedeEscribir.value && borrador.sendable && !!(texto.value.trim() || borrador.files.length))
// Para el lector de pantalla: cómo va cada archivo, y por qué no se puede enviar.
const detalleArchivo = (f: DraftFile) => f.error ?? (f.ready ? formatSize(f.size) : 'Preparando…')
const avisoArchivos = computed(() => borrador.problem ?? borrador.files.map((f) => `${f.name}: ${detalleArchivo(f)}`).join('. '))
const selector = useTemplateRef<HTMLInputElement>('selector')
const encima = ref(false)
async function adjuntar(files: FileList | null | undefined): Promise<void> {
  const lista = [...(files ?? [])]
  if (selector.value) selector.value.value = '' // elegir otra vez el mismo archivo también cuenta
  caja.value?.focus()
  const todos = borrador.files.length + lista.length <= LIMITS.count
  if (!todos) toast('warn', `Como mucho, ${LIMITS.count} archivos por mensaje`)
  await borrador.add(lista)
}
function quitar(key: number): void {
  borrador.remove([key])
  caja.value?.focus()
}
// Copiar de Word o Excel trae el texto y además su foto: ahí se pega el texto.
function alPegar(e: ClipboardEvent): void {
  if (!e.clipboardData?.files.length || e.clipboardData.getData('text/plain')) return
  e.preventDefault()
  void adjuntar(e.clipboardData.files)
}
function alArrastrar(e: DragEvent): void {
  if (!e.dataTransfer?.types.includes('Files')) return
  e.preventDefault() // también si ahora no se puede escribir: soltarlo no abre el archivo en la pestaña
  encima.value = true
}
function alSalir(e: DragEvent): void {
  if (!(e.currentTarget as Element).contains(e.relatedTarget as Node | null)) encima.value = false
}
function alSoltar(e: DragEvent): void {
  if (!e.dataTransfer?.files.length) return
  e.preventDefault()
  encima.value = false
  if (chat.value && estado.value?.connection !== 'stopped') void adjuntar(e.dataTransfer.files)
}

const caja = useTemplateRef<HTMLTextAreaElement>('caja')
async function enviar(): Promise<void> {
  const sesion = chat.value
  if (!sesion || !sePuedeEnviar.value) return
  const donde = titulo.value
  const escrito = texto.value
  const archivos = [...borrador.files]
  if (await sesion.send(escrito, false, archivos.map((f) => f.ready!))) {
    borrador.remove(archivos.map((f) => f.key))
    if (texto.value === escrito) texto.value = ''
    alFinal = true // what you just sent, and its answer, stay in view
  } else if (chat.value !== sesion) {
    // Ya no estás en ese chat: aquí su aviso no se ve.
    toast('bad', `Tu mensaje en «${donde}» no se ha enviado`, sesion.state.notice ?? undefined)
  }
}
function alTeclear(e: KeyboardEvent): void {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    void enviar()
  }
}
// La caja crece con el texto hasta seis líneas.
watch(texto, () =>
  nextTick(() => {
    const el = caja.value
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`
  }),
)

// Si estás al final, lo nuevo se queda a la vista; si subiste a leer, no te mueve.
// Como mucho un desplazamiento por fotograma, aunque lleguen muchos tokens.
const firma = computed(() => `${pasados.value.length}:${vivos.value.length}:${vivos.value.at(-1)?.text.length ?? 0}`)
let alFinal = true
let fotograma = 0
const alDesplazar = () => (alFinal = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 160)
window.addEventListener('scroll', alDesplazar, { passive: true })
onBeforeUnmount(() => {
  window.removeEventListener('scroll', alDesplazar)
  cancelAnimationFrame(fotograma)
})
watch(firma, () => {
  if (!alFinal || fotograma) return
  fotograma = requestAnimationFrame(() => {
    fotograma = 0
    // Follow the end, except when the newest line is Fogar's and has grown taller than the screen
    // (OpenClaw often sends the whole answer at once): then stop at its start so it is read from the
    // top, and stop following (the reader takes it from there). Never scroll back up.
    const bottom = document.documentElement.scrollHeight
    const last = [...document.querySelectorAll('.vivos .mensaje')].at(-1)
    const fogar = last !== undefined && !last.matches('.propio')
    const start = fogar ? last.getBoundingClientRect().top + window.scrollY - 96 : bottom
    if (fogar && bottom - start > window.innerHeight) {
      if (start > window.scrollY) window.scrollTo({ top: start })
      alFinal = false
      return
    }
    window.scrollTo({ top: bottom })
  })
})
</script>

<template>
  <div class="conversacion" @dragover="alArrastrar" @dragleave="alSalir" @drop="alSoltar">
    <header class="titulo">
      <RouterLink to="/conversaciones" class="volver fg-meta"><FgIcono nombre="izquierda" :tam="16" />Conversaciones</RouterLink>
      <div class="cabeza">
        <h1 class="fg-h1">{{ titulo }}</h1>
        <MenuConversacion v-if="conv" :key="id" :conversacion="conv" :titulo="titulo" @actua="(que) => que === 'eliminar' && salir()" @archivada="salir" />
      </div>
      <p v-if="meta" class="fg-meta">{{ meta }}</p>
      <p v-else-if="conversations.loaded && !conv && !historia" class="fg-meta">No encuentro esta conversación.</p>
    </header>

    <section class="hilo" aria-label="Lo que se ha dicho">
      <div v-if="historia?.has_more" class="anteriores">
        <p class="fg-meta">Hay mensajes anteriores.</p>
        <FgBoton tam="sm" :ocupado="cargando" @click="cargarHistoria(1000)">Ver hasta mil</FgBoton>
      </div>
      <MensajeConversacion v-for="m in pasados" :key="m.key" v-bind="m.props">
        <template v-if="m.archivos" #adjuntos><AdjuntosMensaje :key="m.archivos.mensaje" v-bind="m.archivos" /></template>
      </MensajeConversacion>
      <div v-if="historiaError" class="fallo">
        <FgEstado tono="bad" :texto="historiaError" />
        <FgBoton tam="sm" :ocupado="cargando" @click="cargarHistoria()">Reintentar</FgBoton>
      </div>
      <p v-else-if="!historia && cargando" class="fg-meta">Leyendo lo que se dijo…</p>
      <p v-else-if="vacia" class="vacia">Todavía no habéis hablado. Escribe abajo para empezar.</p>
      <!-- Siempre en el DOM: una región creada con su texto ya puesto no se anuncia. The inner span is
           re-created on each end of turn, so the same sentence twice is read twice. -->
      <span class="fg-solo-lector" aria-live="polite"><span :key="avisoFinN">{{ avisoFin }}</span></span>
      <!-- The inner span is re-created on each announcement, so the same sentence twice is read twice. -->
      <span class="fg-solo-lector" aria-live="assertive"><span :key="avisoN">{{ avisoAprobacion }}</span></span>
      <!-- Results are read here, once, when their line appears (the urgent region only announces requests). -->
      <div v-if="vivos.length || recibos.sueltos.length" class="vivos" aria-live="polite" aria-relevant="additions text">
        <ApprovalReceipt v-for="a in recibos.sueltos" :key="a.id" :approval="a" />
        <template v-for="l in vivos" :key="l.key">
          <MensajeVivo
            :linea="l"
            :conversacion="id"
            :ahora="ahora"
            :primero-en-cola="l.key === primeroEnCola && turnoAbierto"
            @quitar="(m) => chat?.withdraw(m)"
            @ahora="chat?.sendNow()"
          />
          <ApprovalReceipt v-for="a in recibos.porLinea.get(l.key) ?? []" :key="a.id" :approval="a" />
        </template>
      </div>
    </section>

    <div v-if="estado" class="pie">
      <span class="fg-solo-lector" role="status">{{ avisoArchivos }}</span>
      <section v-if="enEspera.length" class="aprobaciones" aria-label="Fogar pide permiso">
        <ApprovalCard
          v-for="a in enDock"
          :key="a.id"
          :approval="a"
          :now="segundo"
          @answer="(d) => chat?.answer(a.id, d)"
        />
        <FgBoton v-if="enEspera.length > 1" tam="sm" :aria-expanded="verTodas" @click="verTodas = !verTodas">
          {{ verTodas ? 'Ver solo la primera' : `y ${enEspera.length - 1} más` }}
        </FgBoton>
      </section>
      <section v-if="estado.connection === 'stopped'" class="banner" role="alert">
        <FgEstado tono="bad" :texto="estado.notice ?? 'El chat se ha parado.'" />
        <FgBoton @click="reintentar">Reintentar</FgBoton>
      </section>
      <form v-else class="redactar" :class="{ encima }" @submit.prevent="enviar">
        <ul v-if="borrador.files.length" class="archivos" aria-label="Archivos para enviar">
          <li v-for="f in borrador.files" :key="f.key">
            <FichaArchivo :nombre="f.name" :miniatura="f.preview" :error="!!f.error" :detalle="detalleArchivo(f)">
              <FgBoton icono="cerrar" solo-icono class="limpio" title="Quitar" :aria-label="`Quitar ${f.name}`" @click="quitar(f.key)" />
            </FichaArchivo>
          </li>
        </ul>
        <p v-if="borrador.problem" class="problema"><FgEstado tono="bad" :texto="borrador.problem" :tam="12" /></p>
        <input ref="selector" type="file" multiple hidden :accept="ACCEPT" @change="adjuntar(selector?.files)" />
        <FgBoton icono="clip" solo-icono class="limpio" title="Adjuntar un archivo o una imagen" aria-label="Adjuntar un archivo o una imagen" @click="selector?.click()" />
        <label for="mensaje" class="fg-solo-lector">Mensaje para Fogar</label>
        <textarea
          id="mensaje"
          ref="caja"
          v-model="texto"
          rows="1"
          placeholder="Escribe a Fogar"
          @keydown="alTeclear"
          @paste="alPegar"
        />
        <FgBoton v-if="turnoAbierto" icono="parar" title="Parar" @click="chat?.cancel()"><span class="rotulo">Parar</span></FgBoton>
        <!-- mousedown.prevent: el botón no se lleva el foco, así la caja lo conserva y el teclado del móvil no se cierra -->
        <FgBoton type="submit" variante="principal" icono="enviar" title="Enviar" :disabled="!sePuedeEnviar" :ocupado="estado.sending && borrador.files.length > 0" @mousedown.prevent><span class="rotulo">Enviar</span></FgBoton>
      </form>
      <!-- Live says nothing you can see (docs/ui/status-marks.md); the line keeps its height so the box never jumps. -->
      <p class="linea fg-meta"><FgEstado v-if="lineaEstado" :tono="lineaEstado.tono" :texto="lineaEstado.texto" :tam="12" callado /></p>
    </div>
  </div>
</template>

<style scoped>
.conversacion {
  display: flex;
  flex-direction: column;
  gap: 28px;
  /* Grows with the window (responsive, not a fixed centred column): prose keeps its own readable
     measure (72ch) inside, tables and code use the whole width. */
  width: 100%;
  min-height: calc(100vh - 100px);
}
.titulo {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.volver {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  align-self: flex-start;
}
.volver:hover {
  color: var(--hueso);
}
.nota {
  margin: 0;
  padding: 14px 16px;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
  color: var(--hueso-suave);
  font-size: 14px;
}
.nota a {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.aprobaciones {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  max-height: 55vh;
  overflow-y: auto;
}
.aprobaciones > :deep(section) {
  align-self: stretch;
}
.hilo,
.vivos {
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.hilo {
  flex: 1 0 auto;
}
.anteriores,
.fallo {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.pie {
  position: sticky;
  bottom: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 0 20px;
  background: linear-gradient(to bottom, rgb(11 16 18 / 0), var(--noche) 18px);
}
.cabeza {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.cabeza h1 {
  min-width: 0;
  overflow-wrap: anywhere;
}
.redactar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 6px;
  padding: 8px;
  border-radius: 24px;
  background: var(--piedra);
  box-shadow: inset 0 0 0 1px var(--veta);
}
.archivos,
.problema {
  flex: 1 0 100%;
  margin: 0;
}
.archivos {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-height: 34vh;
  padding: 4px;
  overflow-y: auto;
  list-style: none;
}
.archivos li {
  max-width: 100%;
  transition:
    opacity 160ms var(--ease-out),
    transform 160ms var(--ease-out);
}
@starting-style {
  .archivos li {
    opacity: 0;
    transform: translateY(4px);
  }
}
.problema {
  padding: 0 8px 4px;
  font-size: 14px;
}
.limpio:not(:hover) {
  background: none;
}
.redactar:focus-within {
  box-shadow: inset 0 0 0 1px var(--hueso-tenue);
}
.redactar.encima {
  box-shadow: inset 0 0 0 2px var(--hueso);
}
textarea {
  flex: 1;
  min-width: 0;
  min-height: 44px;
  max-height: 168px;
  padding: 11px 0;
  border: 0;
  background: none;
  color: var(--hueso);
  font-size: 16px;
  line-height: 1.4;
  resize: none;
  outline: none;
}
/* Estrecho: los botones se quedan en su icono, así la caja no corta «Escribe a Fogar». El rótulo sigue ahí para el lector de pantalla. */
@media (max-width: 760px) {
  .redactar > :deep(.boton) {
    width: 44px;
    padding: 0;
  }
  .rotulo {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
}
.banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px 16px;
  padding: 18px 20px;
  border-radius: var(--radio-bloque);
  background: var(--piedra-alta);
}
.linea {
  display: flex;
  align-items: center;
  min-height: 20px;
  margin: 0;
  padding-left: 16px;
}
.vacia {
  margin: 0;
  font-size: 15px;
  color: var(--hueso-suave);
}
@media (max-width: 760px) {
  .conversacion {
    min-height: calc(100vh - 180px);
  }
  .pie {
    bottom: calc(61px + env(safe-area-inset-bottom));
    padding-bottom: 12px;
  }
}
</style>
