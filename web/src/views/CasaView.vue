<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useRouter } from 'vue-router'
import { ACTIONS_PAGE, deletePolicy, errorCode, errorHaCode, errorReason, getActions, getControls, getPolicies, postAction, putPolicy } from '@/api/haControl'
import { followHaStream } from '@/api/haStream'
import type { StreamConnection } from '@/api/stateStream'
import type { HaActionRow, HaControls, HaEntity, HaOrder, HaPolicy, HaPolicyMode, HaSnapshot, HaStreamEvent, HaSummary } from '@/api/types'
import ControlEntidad from '@/components/ControlEntidad.vue'
import DecirAlgo from '@/components/DecirAlgo.vue'
import FgBoton from '@/components/FgBoton.vue'
import FgCampo from '@/components/FgCampo.vue'
import { MODOS, accionLegible, actionError, agrupar, aplicarEstado, controlsFor, denyLabel, estadoLegible, filtrar, firmaControl, firmaControles, haRejection, porNombre, resultadoLegible, textoCabecera } from '@/lib/casa'
import { formatDateTime, formatRelative } from '@/lib/format'
import { toast } from '@/lib/toasts'
import { useLiveStore } from '@/stores/live'
import { useSessionStore } from '@/stores/session'

// La casa de Home Assistant, en vivo (#462): lo que Fogar sabe de las plantas, las áreas y las
// entidades. Desde la I3 (#464) también se controla: cada entidad pinta lo que el gateway deja
// hacer a quien mira (`GET /home/ha/controls`); la política y el catálogo viven en el gateway,
// aquí solo se pregunta, se confirma y se avisa. El estado nuevo llega por el SSE de siempre.
const live = useLiveStore()
const session = useSessionStore()
const router = useRouter()
// Lo de admin de la casa lo decide el gateway (`manage` entre los niveles de ESTE aparato, de
// /auth/me), no el rol de la persona ni un scope suelto: un aparato con menos que su dueño no debe
// enseñar lo que el gateway le negará.
const ajusta = computed(() => session.can('settings') && session.can('house.open'))
const veActividad = computed(() => session.can('audit'))

const resumen = shallowRef<HaSummary | null>(null)
const snapshot = shallowRef<HaSnapshot | null>(null)
const conexion = ref<StreamConnection>('connecting')
const texto = ref('')
const dominio = ref('')
const prohibido = ref(false)

// Los controles (y los ajustes) se piden con la primera foto de cada conexión que no reanuda (al
// entrar, o tras un corte del gateway por permisos), cuando una foto o un evento cambian algo que los
// decide (`firmaControl`) y cuando el gateway avisa de que cambió un ajuste (`controls`); no con cada foto.
let primeraFoto = false
let firmaCargada: string | null = null
function recargarControles(): void {
  void cargarControles()
  if (ajusta.value) void cargarAjustes()
}

function recibir(evento: HaStreamEvent): void {
  if (evento.type === 'status') {
    resumen.value = evento
    // Fuera de `ready` el gateway ya borró su copia: tampoco se enseña la vieja, ni sus controles.
    if (evento.status !== 'ready') {
      snapshot.value = null
      vuelta++
      controles.value = {}
      pendiente.value = null
      firmaCargada = null
    }
    return
  }
  const primera = primeraFoto
  primeraFoto = false // tras el `status`, la foto llega primero o no llega (se reanudó)
  if (evento.type === 'snapshot') {
    snapshot.value = evento
    // Una copia nueva puede traer otras entidades (también sin clasificar) y otra exposición a Assist.
    const firma = firmaControles(evento.entities)
    if (primera || firma !== firmaCargada) recargarControles()
    firmaCargada = firma
  } else if (evento.type === 'controls') recargarControles()
  else if (snapshot.value) {
    const antes = snapshot.value.entities.find((e) => e.entity_id === evento.entity_id)
    snapshot.value = aplicarEstado(snapshot.value, evento)
    const despues = snapshot.value.entities.find((e) => e.entity_id === evento.entity_id)
    if (antes && despues && firmaControl(antes) !== firmaControl(despues)) {
      firmaCargada = firmaControles(snapshot.value.entities)
      recargarControles()
    }
  }
}

function salir(): void {
  session.signOut()
  void router?.replace('/conectar')
}

// Qué puede hacer quien mira con cada entidad. Sin respuesta (la copia aún no está, sin red) la
// casa queda en solo lectura: no es un error que haya que enseñar.
const controles = shallowRef<HaControls>({})
let vuelta = 0 // cada petición lo sube: una respuesta atrasada no pisa a la última
async function cargarControles(): Promise<void> {
  const mia = ++vuelta
  try {
    const nuevos = await getControls()
    if (mia === vuelta) controles.value = nuevos
  } catch (e) {
    if (errorCode(e) === 'unauthorized') return salir()
    if (mia === vuelta) controles.value = {}
  }
}

/** Un fallo de una orden o de un ajuste: su mensaje fijo. Un 401 cierra la sesión. */
function avisar(e: unknown): void {
  const code = errorCode(e)
  if (code === 'unauthorized') return salir()
  const texto = code === 'ha_action_failed' ? haRejection(errorHaCode(e)) : actionError(code)
  toast('bad', texto, code === 'action_not_allowed' ? denyLabel(errorReason(e)) : undefined)
}

// Órdenes: una por entidad a la vez; mientras está en vuelo, su control queda ocupado.
const enVuelo = ref<Set<string>>(new Set())
interface Pendiente {
  entity: HaEntity
  order: HaOrder
}
const pendiente = shallowRef<Pendiente | null>(null) // la acción delicada que espera el «sí»
const botonCancelar = ref<HTMLElement | null>(null)
let antesDelDialogo: HTMLElement | null = null

function preguntar(entity: HaEntity, order: HaOrder): void {
  antesDelDialogo = document.activeElement instanceof HTMLElement ? document.activeElement : null
  pendiente.value = { entity, order }
  // El foco entra en «Cancelar»: un Intro de más nunca abre una puerta.
  void nextTick(() => botonCancelar.value?.focus())
}
function cerrarDialogo(): void {
  pendiente.value = null
  antesDelDialogo?.focus()
  antesDelDialogo = null
}
function aceptar(): void {
  const p = pendiente.value
  cerrarDialogo()
  if (p) void mandar(p.entity, p.order, true)
}

function actuar(entity: HaEntity, order: HaOrder): void {
  if (enVuelo.value.has(entity.entity_id)) return
  const control = controlsFor(entity.entity_id, controles.value).find((c) => c.action === order.action)
  if (control?.decision === 'confirm') preguntar(entity, order)
  else void mandar(entity, order, false)
}

async function mandar(entity: HaEntity, order: HaOrder, confirm: boolean): Promise<void> {
  const id = entity.entity_id
  if (enVuelo.value.has(id)) return
  enVuelo.value = new Set(enVuelo.value).add(id)
  try {
    await postAction(id, confirm ? { ...order, confirm: true } : order)
  } catch (e) {
    const code = errorCode(e)
    // Los controles iban atrasados (un admin la acaba de marcar delicada): se pregunta ahora.
    if (code === 'confirmation_required' && !confirm) preguntar(entity, order)
    else avisar(e)
    // Lo que se puede hacer ha cambiado respecto a lo pintado.
    if (code === 'action_not_allowed' || code === 'confirmation_required' || code === 'unsupported_action') void cargarControles()
  } finally {
    const resto = new Set(enVuelo.value)
    resto.delete(id)
    enVuelo.value = resto
    if (veActividad.value && session.token) void cargarActividad()
  }
}

// Según su rol: el ajuste por entidad («Desde Fogar») y el registro («Actividad de la casa»).
const ajustes = shallowRef<Map<string, HaPolicy>>(new Map())
const clasificables = shallowRef<Set<string>>(new Set())
const idsSinClasificar = shallowRef<Set<string>>(new Set())
let vueltaAjustes = 0
const abierta = ref<string | null>(null) // la entidad con su ajuste a la vista
const guardandoAjuste = ref<string | null>(null)
async function cargarAjustes(): Promise<void> {
  const mia = ++vueltaAjustes
  try {
    const r = await getPolicies()
    if (mia !== vueltaAjustes) return
    ajustes.value = new Map(r.policies.map((p) => [p.entity_id, p]))
    clasificables.value = new Set(r.classifiable)
    idsSinClasificar.value = new Set(r.unclassified)
  } catch (e) {
    if (errorCode(e) === 'unauthorized') salir()
  }
}
/** Lo que enseña el selector: un modo que esta web no conoce cuenta como «no se toca», igual que en el gateway. */
function modoDe(id: string): '' | HaPolicyMode {
  const p = ajustes.value.get(id)
  if (!p) return ''
  // Una «Cotidiana» que ya no vale (se dio a otro aparato, o ahora es un garaje) no cuenta.
  if (p.mode === 'everyday') return clasificables.value.has(id) && !idsSinClasificar.value.has(id) ? 'everyday' : ''
  return modoGuardado(p)
}
const modoGuardado = (p: HaPolicy): HaPolicyMode => (p.known && Object.hasOwn(MODOS, p.mode) ? (p.mode as HaPolicyMode) : 'blocked')
async function cambiarAjuste(id: string, modo: '' | HaPolicyMode): Promise<void> {
  if (guardandoAjuste.value) return
  guardandoAjuste.value = id
  try {
    if (modo) await putPolicy(id, modo)
    else await deletePolicy(id)
  } catch (e) {
    avisar(e)
  } finally {
    guardandoAjuste.value = null
    // Pase lo que pase, lo que se ve es lo que hay guardado.
    if (session.token) await Promise.all([cargarAjustes(), cargarControles()])
  }
}
function alCambiarAjuste(id: string, e: Event): void {
  const select = e.target as HTMLSelectElement
  const modo = select.value as '' | HaPolicyMode
  select.value = modoDe(id) // el selector enseña lo guardado: cambia cuando el gateway lo acepta
  void cambiarAjuste(id, modo)
}

const actividad = shallowRef<HaActionRow[]>([])
const hayMas = ref(false)
const cargandoMas = ref(false)
/** La primera página: al entrar, entera; después, solo lo nuevo delante de lo ya visto. */
async function cargarActividad(): Promise<void> {
  try {
    const filas = await getActions()
    const ultima = actividad.value[0]?.id
    if (ultima === undefined) {
      actividad.value = filas
      hayMas.value = filas.length === ACTIONS_PAGE
    } else actividad.value = [...filas.filter((f) => f.id > ultima), ...actividad.value]
  } catch (e) {
    if (errorCode(e) === 'unauthorized') salir()
  }
}
async function verMas(): Promise<void> {
  const ultima = actividad.value.at(-1)
  if (!ultima || cargandoMas.value) return
  cargandoMas.value = true
  try {
    const filas = await getActions(ultima.id)
    actividad.value = [...actividad.value, ...filas.filter((f) => f.id < ultima.id)]
    hayMas.value = filas.length === ACTIONS_PAGE
  } catch (e) {
    avisar(e)
  } finally {
    cargandoMas.value = false
  }
}
const nombres = computed(() => new Map((snapshot.value?.entities ?? []).map((e) => [e.entity_id, e.name || e.entity_id])))
// «máquina» solo si lo fue (`actor`): un aparato que ya no existe (se borró a su persona) deja
// `device` a null y no es la máquina.
const quien = (f: HaActionRow) => [f.actor === 'machine' ? 'máquina' : (f.device?.name ?? 'aparato borrado'), f.user?.name].filter(Boolean).join(' · ')
const que = (f: HaActionRow) => `${accionLegible(f.entity_id.split('.')[0] ?? '', f.action)} · ${nombres.value.get(f.entity_id) ?? f.entity_id}`
// Lo que la integración de HA no dejó pasar (`reason` = su `ha_code`) dice por dónde mirar.
const como = (f: HaActionRow) =>
  f.outcome === 'denied'
    ? `${resultadoLegible(f.outcome)} · ${denyLabel(f.reason)}`
    : f.outcome === 'ha_action_failed' && f.reason === 'not_allowed'
      ? `${resultadoLegible(f.outcome)} · ¿expuesta a Assist?`
      : resultadoLegible(f.outcome)
// Ajustes que no se ven en la casa y pueden volver a valer: de entidades ocultas o que ya no están en HA,
// o una «Cotidiana» que hoy no vale. Se listan aparte para poder quitarlos.
const ocultas = computed(() => new Set((snapshot.value?.entities ?? []).filter((e) => e.hidden).map((e) => e.entity_id)))
const huerfanos = computed(() => (snapshot.value ? [...ajustes.value.values()].filter((p) => !nombres.value.has(p.entity_id) || ocultas.value.has(p.entity_id) || !modoDe(p.entity_id)) : []))

// Lo que pide permiso solo porque Fogar no sabe qué hace. Lo nuevo entra solo, con la copia siguiente.
const sinClasificar = computed(() =>
  (snapshot.value?.entities ?? [])
    .filter((e) => idsSinClasificar.value.has(e.entity_id))
    .sort((a, b) => porNombre(a.name || a.entity_id, b.name || b.entity_id)),
)
const opcionesDe = (id: string) => (Object.keys(MODOS) as HaPolicyMode[]).filter((m) => m !== 'everyday' || clasificables.value.has(id))

const dialogo = ref<HTMLElement | null>(null)
function alTeclear(e: KeyboardEvent): void {
  if (!pendiente.value) return
  if (e.key === 'Escape') return cerrarDialogo()
  // El Tab no sale del diálogo (aria-modal no lo impide solo): da la vuelta entre sus botones.
  if (e.key !== 'Tab' || !dialogo.value) return
  const botones = [...dialogo.value.querySelectorAll<HTMLElement>('button:not([disabled])')]
  if (!botones.length) return
  const i = botones.indexOf(document.activeElement as HTMLElement)
  if (e.shiftKey ? i <= 0 : i === -1 || i === botones.length - 1) {
    e.preventDefault()
    botones[e.shiftKey ? botones.length - 1 : 0]!.focus()
  }
}

// «sincronizado hace …» se mueve solo con el reloj.
const ahora = ref(new Date())
let reloj: ReturnType<typeof setInterval> | null = null

let parar: (() => void) | null = null
onMounted(() => {
  reloj = setInterval(() => (ahora.value = new Date()), 30_000)
  if (!session.token) return
  document.addEventListener('keydown', alTeclear)
  parar = followHaStream({
    token: session.token,
    onEvent: recibir,
    onOpen: () => (primeraFoto = true),
    onConnection: (c) => (conexion.value = c),
    onUnauthorized: salir,
    // Sin `home:read` ni `home:control` la sesión sigue valiendo: solo se avisa.
    onForbidden: () => (prohibido.value = true),
  })
  void cargarControles()
  if (ajusta.value) void cargarAjustes()
  if (veActividad.value) void cargarActividad()
})
onBeforeUnmount(() => {
  parar?.()
  document.removeEventListener('keydown', alTeclear)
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

    <DecirAlgo v-if="session.can('house.announce')" @salir="salir" />

    <details v-if="ajusta && sinClasificar.length" class="sin-clasificar" data-testid="sin-clasificar">
      <summary><span class="fg-h2">Sin clasificar</span> <small>· {{ sinClasificar.length }}</small></summary>
      <p class="fg-meta">
        Fogar no sabe qué hay detrás de estos aparatos, así que piden permiso. Marca «Cotidiana» lo que cualquiera que controle la casa, y los
        asistentes, puedan usar sin preguntar. No lo hagas con lo que abra una puerta o encienda una caldera.
      </p>
      <ul class="entidades">
        <li v-for="e in sinClasificar" :key="e.entity_id" class="por-clasificar">
          <span class="que">{{ e.name || e.entity_id }}<br /><code class="fg-meta id">{{ e.entity_id }}</code></span>
          <span class="opciones" role="group" :aria-label="`Clasificar ${e.name || e.entity_id}`">
            <FgBoton v-for="m in opcionesDe(e.entity_id)" :key="m" tam="sm" :disabled="guardandoAjuste !== null" @click="cambiarAjuste(e.entity_id, m)">{{ MODOS[m] }}</FgBoton>
          </span>
        </li>
      </ul>
    </details>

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
            <li v-for="e in a.entidades" :key="e.entity_id" class="entidad" :data-entidad="e.entity_id">
              <span class="nombre">
                {{ e.name || e.entity_id }}
                <span v-if="e.exposed === true" class="assist" data-testid="assist" title="Visible para Assist">Assist</span>
              </span>
              <code class="fg-meta id">{{ e.entity_id }}</code>
              <span class="estado" :class="{ tenue: e.state === null || e.state === 'unavailable' || e.state === 'unknown' }">{{ estadoLegible(e) }}</span>
              <div v-if="controlsFor(e.entity_id, controles).length || (ajusta && ajustes.has(e.entity_id))" class="mandos">
                <ControlEntidad :entity="e" :controls="controlsFor(e.entity_id, controles)" :ocupado="enVuelo.has(e.entity_id)" @act="actuar(e, $event)" />
                <FgBoton
                  v-if="ajusta"
                  class="ajustes-boton"
                  tam="sm"
                  :aria-expanded="abierta === e.entity_id"
                  :aria-label="`Ajustes de ${e.name || e.entity_id}`"
                  @click="abierta = abierta === e.entity_id ? null : e.entity_id"
                >Ajustes</FgBoton>
              </div>
              <div v-if="ajusta && abierta === e.entity_id" class="ajuste" data-testid="ajuste">
                <label :for="`ajuste-${e.entity_id}`">Desde Fogar</label>
                <select :id="`ajuste-${e.entity_id}`" :value="modoDe(e.entity_id)" :disabled="guardandoAjuste !== null" @change="alCambiarAjuste(e.entity_id, $event)">
                  <option value="">Según el catálogo</option>
                  <option v-for="m in opcionesDe(e.entity_id)" :key="m" :value="m">{{ MODOS[m] }}</option>
                </select>
                <p class="fg-meta">
                  <template v-if="ajustes.get(e.entity_id)?.known === false">Este gateway no reconoce el ajuste guardado: cuenta como «No se toca».</template>
                  <template v-else-if="modoDe(e.entity_id) === 'all_delicate'">Todo lo que se haga con ella pide confirmación y poder abrir puertas.</template>
                  <template v-else-if="modoDe(e.entity_id) === 'blocked'">Nadie la cambia desde Fogar, tampoco un dueño. Se sigue viendo.</template>
                  <template v-else-if="modoDe(e.entity_id) === 'everyday'">Quien pueda controlar la casa la usa sin confirmar, también los asistentes.</template>
                  <template v-else-if="idsSinClasificar.has(e.entity_id)">Fogar no sabe qué hace: pide confirmación y poder abrir puertas.</template>
                  <template v-else>Lo cotidiano, quien pueda controlar la casa; lo delicado, quien pueda abrir puertas y con confirmación.</template>
                </p>
              </div>
            </li>
          </ul>
        </section>
      </section>
    </template>
    <p v-else-if="hayEntidades" class="fg-meta">Nada coincide con la búsqueda.</p>
    <p v-else-if="snapshot" class="fg-meta">Home Assistant no tiene entidades que enseñar.</p>
    <p v-else-if="resumen?.status === 'disabled'" class="fg-meta">El interruptor de Fogar está apagado en Home Assistant. La casa vuelve cuando se encienda allí.</p>
    <p v-else-if="!prohibido" class="fg-meta">Aquí aparece la casa en cuanto Home Assistant se sincronice con Fogar.</p>

    <section v-if="ajusta && huerfanos.length" class="huerfanos" data-testid="ajustes-huerfanos" aria-labelledby="h-huerfanos">
      <h2 id="h-huerfanos" class="fg-h2">Otros ajustes guardados</h2>
      <p class="fg-meta">De entidades ocultas o que ya no están en Home Assistant, y «Cotidiana» que hoy no valen. Podrían volver a valer: si no los quieres, quítalos.</p>
      <ul class="entidades">
        <li v-for="p in huerfanos" :key="p.entity_id" class="huerfano">
          <code class="id">{{ p.entity_id }}</code>
          <span class="fg-meta">{{ MODOS[modoGuardado(p)] }}</span>
          <FgBoton tam="sm" :disabled="guardandoAjuste !== null" :aria-label="`Quitar el ajuste de ${p.entity_id}`" @click="cambiarAjuste(p.entity_id, '')">Quitar</FgBoton>
        </li>
      </ul>
    </section>

    <section v-if="veActividad && !prohibido" class="actividad" data-testid="actividad" aria-labelledby="h-actividad">
      <h2 id="h-actividad" class="fg-h2">Actividad de la casa</h2>
      <ul v-if="actividad.length" class="entidades">
        <li v-for="f in actividad" :key="f.id" class="hecho">
          <span class="que">{{ que(f) }}</span>
          <span class="fg-meta">{{ quien(f) }}</span>
          <span class="fg-meta" :class="{ mal: f.outcome !== 'ok' }">{{ como(f) }}</span>
          <time class="fg-meta" :datetime="f.at">{{ formatDateTime(f.at) }}</time>
        </li>
      </ul>
      <p v-else class="fg-meta">Aquí se apunta cada orden que se da a la casa desde Fogar: quién, qué y cómo acabó.</p>
      <FgBoton v-if="hayMas" class="mas" tam="sm" :ocupado="cargandoMas" @click="verMas">Ver más</FgBoton>
    </section>

    <div v-if="pendiente" class="telon" @click.self="cerrarDialogo">
      <div ref="dialogo" class="dialogo" role="alertdialog" aria-modal="true" aria-labelledby="h-confirmar" aria-describedby="p-confirmar">
        <h2 id="h-confirmar" class="fg-h2">¿{{ accionLegible(pendiente.entity.domain, pendiente.order.action) }} {{ pendiente.entity.name || pendiente.entity.entity_id }}?</h2>
        <p id="p-confirmar" class="fg-suave">Es una acción delicada: Fogar la hace solo si la confirmas.</p>
        <div class="dialogo-botones">
          <button ref="botonCancelar" type="button" class="cancelar" @click="cerrarDialogo">Cancelar</button>
          <FgBoton variante="principal" data-testid="aceptar" @click="aceptar">Confirmar</FgBoton>
        </div>
      </div>
    </div>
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
.mandos {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  margin-top: 4px;
}
.ajustes-boton {
  margin-left: auto;
}
.ajuste {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding-top: 8px;
}
.ajuste select {
  height: 36px;
  font-size: 14px;
}
.ajuste p {
  flex: 1 1 100%;
  margin: 0;
}
.huerfanos,
.actividad {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.huerfano,
.hecho {
  display: grid;
  gap: 4px 16px;
  align-items: center;
  padding: 12px 16px;
}
.sin-clasificar {
  display: flex;
  flex-direction: column;
}
.sin-clasificar summary {
  padding: 8px 0;
  cursor: pointer;
}
.sin-clasificar summary .fg-h2 {
  display: inline;
}
.sin-clasificar p {
  margin: 0 0 12px;
  max-width: 68ch;
}
.por-clasificar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  padding: 12px 16px;
}
.por-clasificar + .por-clasificar {
  border-top: 1px solid var(--veta);
}
.opciones {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.huerfano {
  grid-template-columns: minmax(0, 1fr) auto auto;
}
.hecho {
  grid-template-columns: minmax(0, 2fr) minmax(0, 1.5fr) minmax(0, 1.5fr) auto;
}
.huerfano + .huerfano,
.hecho + .hecho {
  border-top: 1px solid var(--veta);
}
.que {
  min-width: 0;
  overflow-wrap: anywhere;
}
.mal {
  color: var(--degradado);
}
.mas {
  align-self: flex-start;
}
.telon {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgb(0 0 0 / 0.6);
}
.dialogo {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: min(440px, 100%);
  padding: 24px;
  border-radius: var(--radio-vidrio);
  background: var(--piedra-alta);
  box-shadow: var(--sombra-vidrio);
}
.dialogo h2,
.dialogo p {
  margin: 0;
  overflow-wrap: anywhere;
}
.dialogo-botones {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 8px;
}
.cancelar {
  height: 44px;
  padding: 0 20px;
  border: 0;
  border-radius: var(--radio-pildora);
  background: var(--velo);
  color: var(--hueso);
  font: inherit;
  font-weight: 550;
  cursor: pointer;
}
.cancelar:hover {
  background: var(--velo-alto);
}
@media (max-width: 760px) {
  .entidad {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .id {
    grid-column: 1 / -1;
    order: 3;
  }
  .mandos,
  .ajuste {
    order: 4;
  }
  .hecho {
    grid-template-columns: minmax(0, 1fr) auto;
  }
}
</style>
