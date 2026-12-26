<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { getAgentsExecution } from '@/api/admin'
import { checkPlugin, getPlugin, installPlugin } from '@/api/plugin'
import type { AgentExecution, PluginJob, PluginOverview } from '@/api/types'
import AccesoOpenClaw from '@/components/AccesoOpenClaw.vue'
import AislarAgentes from '@/components/AislarAgentes.vue'
import FgBoton from '@/components/FgBoton.vue'
import FgEstado from '@/components/FgEstado.vue'
import FgIcono from '@/components/FgIcono.vue'
import { copyText } from '@/lib/clipboard'
import { dondeEjecuta } from '@/lib/ejecucion'
import { formatDateTime, formatShortDate } from '@/lib/format'
import { serviceTone } from '@/lib/health'
import { cannotInstallText, jobText, manualSteps, pluginError } from '@/lib/plugin'
import { toast } from '@/lib/toasts'
import { useLiveStore } from '@/stores/live'

// Ajustes → Orquestador: la conexión con OpenClaw (lo mismo que enseña Estado) y el plugin Fogar:
// la versión instalada, las publicadas con sus notas (texto, nunca HTML) y su instalación.
const live = useLiveStore()

const CONEXION = { ok: 'Conectado', warn: 'Reconectando', bad: 'Sin conexión', off: 'Sin conexión' } as const
const conexion = computed(() => {
  const o = live.state?.services.orchestrator
  if (!o) return null
  const tono = serviceTone(o)
  return { tono, texto: CONEXION[tono] }
})

// Dónde ejecuta cada agente. Aparte del plugin: un fallo aquí no tumba lo demás.
const agentes = ref<AgentExecution[] | null>(null)
const agentesError = ref(false)
async function cargarAgentes(): Promise<void> {
  try {
    agentes.value = await getAgentsExecution()
    agentesError.value = false
  } catch {
    agentesError.value = true
  }
}
onMounted(() => void cargarAgentes())

const datos = ref<PluginOverview | null>(null)
const cargando = ref(true)
const comprobando = ref(false)
const instalando = ref(false)
const error = ref<string | null>(null)
// La instalación según la API (la lectura o el 202); el stream de estado (`tools.job`) la va poniendo al día.
const trabajo = ref<PluginJob | null>(null)

async function cargar(leer: () => Promise<PluginOverview> = getPlugin): Promise<void> {
  try {
    const d = await leer()
    datos.value = d
    trabajo.value = d.job
    error.value = null
  } catch (e) {
    error.value = pluginError(e)
  } finally {
    cargando.value = false
  }
}
onMounted(() => void cargar())

async function comprobar(): Promise<void> {
  if (comprobando.value) return
  comprobando.value = true
  try {
    await cargar(checkPlugin)
  } finally {
    comprobando.value = false
  }
}

// El más reciente de los dos: justo tras el 202 el stream aún puede traer la instalación anterior.
const job = computed<PluginJob | null>(() => {
  const vivo = live.state?.tools?.job ?? null
  const local = trabajo.value
  if (!vivo || !local) return vivo ?? local
  return local.started_at > vivo.started_at ? local : vivo
})
const enCurso = computed(() => job.value?.status === 'installing')
const tonoJob = computed(() => (job.value?.status === 'done' ? 'ok' : 'bad'))
// Al acabar, la versión instalada ha cambiado (o no): se vuelve a leer.
watch(
  () => job.value?.status,
  (ahora, antes) => {
    if (antes === 'installing' && ahora !== 'installing') void cargar()
  },
)

const instalada = computed(() => datos.value?.installed ?? null)
const versiones = computed(() => datos.value?.available ?? [])
const puedeInstalar = computed(() => Boolean(datos.value?.can_install) && !enCurso.value && !instalando.value)

// A mano, en la máquina de OpenClaw: los mismos pasos que da `fogar-gw plugin update` (cli/plugin.py).
const manual = computed(() => {
  const d = datos.value
  if (!d || d.can_install) return null
  return { texto: cannotInstallText(d.reason), comandos: d.latest ? manualSteps(d.latest).join('\n') : null }
})
const campo = useTemplateRef<HTMLTextAreaElement>('campo')
async function copiar(): Promise<void> {
  const comandos = manual.value?.comandos
  if (!comandos) return
  if (await copyText(comandos, campo.value)) toast('ok', 'Comandos copiados', 'Pégalos en la máquina de OpenClaw.')
  else toast('warn', 'No he podido copiarlos', 'Están seleccionados: cópialos con el teclado.')
}

// Confirmar antes de instalar: OpenClaw recarga el plugin y una herramienta en curso puede fallar.
const pendiente = ref<string | null>(null)
const dialogo = useTemplateRef<HTMLElement>('dialogo')
const botonCancelar = useTemplateRef<HTMLElement>('botonCancelar')
let antesDelDialogo: HTMLElement | null = null

function preguntar(version: string): void {
  antesDelDialogo = document.activeElement instanceof HTMLElement ? document.activeElement : null
  pendiente.value = version
  // El foco entra en «Cancelar»: un Intro de más no instala nada.
  void nextTick(() => botonCancelar.value?.focus())
}
const progreso = useTemplateRef<HTMLElement>('progreso')
function cerrarHacia(destino: HTMLElement | null): void {
  pendiente.value = null
  destino?.focus()
  antesDelDialogo = null
}
function cerrarDialogo(): void {
  cerrarHacia(antesDelDialogo)
}
// Lo que pide el plugin nuevo: se enseña y solo este botón lo acepta.
const permisos = computed(() => (job.value?.reason === 'consent_required' ? (job.value.consent ?? null) : null))
function aceptar(): Promise<void> {
  return instalar(pendiente.value)
}
async function instalar(version: string | null, permisosVistos = false): Promise<void> {
  // El botón «Instalar X» se desactiva y, al acabar, desaparece: el foco va al progreso.
  cerrarHacia(progreso.value)
  if (!version || instalando.value) return
  instalando.value = true
  error.value = null
  try {
    trabajo.value = await installPlugin(version, permisosVistos)
  } catch (e) {
    error.value = pluginError(e)
  } finally {
    instalando.value = false
  }
}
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
onMounted(() => document.addEventListener('keydown', alTeclear))
onBeforeUnmount(() => document.removeEventListener('keydown', alTeclear))
</script>

<template>
  <div class="pantalla">
    <header class="titulo">
      <RouterLink to="/ajustes" class="volver fg-meta"><FgIcono nombre="izquierda" :tam="16" />Ajustes</RouterLink>
      <h1 class="fg-h1">Orquestador</h1>
      <p class="fg-sub">OpenClaw es quien piensa las respuestas; el plugin Fogar le da las herramientas de tus aparatos.</p>
    </header>

    <section aria-labelledby="h-conexion" class="bloque">
      <h2 id="h-conexion" class="fg-h2">Conexión con OpenClaw</h2>
      <template v-if="live.state">
        <FgEstado v-if="conexion" :tono="conexion.tono" :texto="conexion.texto" data-testid="conexion" />
        <AccesoOpenClaw :access="live.state.services.orchestrator" />
      </template>
      <p v-else class="fg-meta">Esperando al gateway…</p>
    </section>

    <section aria-labelledby="h-agentes" class="bloque">
      <h2 id="h-agentes" class="fg-h2">Dónde ejecuta cada agente</h2>
      <p class="fg-suave explica">Un agente «en el servidor» puede leer y cambiar lo que hay en la máquina de OpenClaw. Se decide en OpenClaw; aquí solo se ve.</p>
      <p v-if="agentesError" role="alert">No pude leerlo de OpenClaw. <FgBoton tam="sm" @click="cargarAgentes">Reintentar</FgBoton></p>
      <p v-else-if="!agentes" class="fg-meta">Leyendo los agentes…</p>
      <p v-else-if="!agentes.length" class="fg-meta">OpenClaw no ha dicho qué agentes tiene.</p>
      <dl v-else class="datos agentes" data-testid="agentes">
        <div v-for="a in agentes" :key="a.agent">
          <dt>{{ a.agent }}</dt>
          <dd>{{ dondeEjecuta(a) }}</dd>
        </div>
      </dl>
    </section>

    <AislarAgentes />

    <section aria-labelledby="h-plugin" class="bloque">
      <div class="cabeza">
        <h2 id="h-plugin" class="fg-h2">Plugin Fogar</h2>
        <FgBoton tam="sm" :ocupado="comprobando" :disabled="cargando" @click="comprobar">Comprobar ahora</FgBoton>
      </div>

      <p v-if="error" class="error" role="alert" data-testid="error">{{ error }}</p>
      <p v-if="cargando" class="fg-meta">Leyendo las versiones…</p>

      <template v-if="datos">
        <dl class="datos">
          <div>
            <dt>Instalada</dt>
            <dd data-testid="instalada">{{ instalada ?? 'No se sabe: el plugin no está instalado u OpenClaw no está conectado' }}</dd>
          </div>
          <div>
            <dt>Comprobado</dt>
            <dd>{{ datos.checked_at ? formatDateTime(datos.checked_at) : 'Nunca' }}</dd>
          </div>
        </dl>

        <p v-if="datos.warning === 'github_unavailable'" class="aviso" data-testid="github">
          <FgEstado tono="warn" texto="GitHub no ha respondido: esta es la última lista que había. Prueba «Comprobar ahora» en un rato." />
        </p>

        <div v-if="manual" class="manual" data-testid="manual">
          <p class="fg-suave">{{ manual.texto }}</p>
          <div v-if="manual.comandos" class="comando">
            <textarea ref="campo" :value="manual.comandos" rows="3" readonly aria-label="Comandos para instalar el plugin a mano" spellcheck="false" @focus="campo?.select()" />
            <FgBoton tam="sm" icono="copiar" @click="copiar">Copiar</FgBoton>
          </div>
          <p v-else class="fg-meta">Cuando haya una versión publicada, aquí verás los comandos.</p>
        </div>
      </template>

      <!-- Siempre en la página: así el lector de pantalla anuncia cada cambio de la instalación. -->
      <p ref="progreso" class="progreso" role="status" tabindex="-1" data-testid="progreso">
        <!-- Sin ruleta (docs/ui/status-marks.md): lo que está en curso lo dice la frase. -->
        <template v-if="job">
          <template v-if="enCurso">{{ jobText(job) }}</template>
          <FgEstado v-else :tono="tonoJob" :texto="jobText(job)" />
        </template>
      </p>

      <div v-if="job && permisos" class="manual" data-testid="permisos">
        <p>El plugin {{ job.version }} pide permisos nuevos para el agente:</p>
        <ul class="permisos">
          <li v-for="t in permisos.tools" :key="t">Herramienta <code>{{ t }}</code></li>
          <li v-for="o in permisos.other" :key="o">Otro: <code>{{ o }}</code></li>
          <li v-if="!permisos.tools.length && !permisos.other.length">Los mismos de antes: OpenClaw pide aceptarlos otra vez.</li>
        </ul>
        <FgBoton class="aceptar-permisos" tam="sm" :disabled="!puedeInstalar" data-testid="aceptar-permisos" @click="instalar(job.version, true)"
          >Aceptar e instalar {{ job.version }}</FgBoton
        >
      </div>

      <template v-if="datos">
        <ul v-if="versiones.length" class="versiones">
          <li v-for="(r, i) in versiones" :key="r.version" class="version" data-testid="version">
            <div class="linea">
              <span class="numero">{{ r.version }}</span>
              <span v-if="r.version === instalada" class="marca">Instalada</span>
              <span v-else-if="i === 0" class="marca">La más nueva</span>
              <span v-if="r.published_at" class="fg-meta">Publicada el {{ formatShortDate(r.published_at) }}</span>
              <FgBoton
                v-if="datos.can_install && r.version !== instalada"
                class="instalar"
                tam="sm"
                :disabled="!puedeInstalar"
                data-testid="instalar"
                @click="preguntar(r.version)"
                >Instalar {{ r.version }}</FgBoton
              >
            </div>
            <details v-if="r.notes">
              <summary>Novedades</summary>
              <p class="notas" data-testid="notas">{{ r.notes }}</p>
            </details>
          </li>
        </ul>
        <p v-else class="fg-meta">No hay versiones publicadas a la vista. Pulsa «Comprobar ahora» para preguntar a GitHub.</p>
      </template>
    </section>

    <div v-if="pendiente" class="telon" @click.self="cerrarDialogo">
      <div ref="dialogo" class="dialogo" role="alertdialog" aria-modal="true" aria-labelledby="h-confirmar" aria-describedby="p-confirmar">
        <h2 id="h-confirmar" class="fg-h2">¿Instalar el plugin Fogar {{ pendiente }}?</h2>
        <p id="p-confirmar" class="fg-suave">
          {{ instalada ? `Ahora tienes la ${instalada}.` : 'No se sabe qué versión tienes ahora.' }} Al terminar, OpenClaw recarga el plugin (tarda hasta un
          minuto). Si en ese momento el agente está usando una herramienta, puede fallar una vez.
        </p>
        <div class="dialogo-botones">
          <button ref="botonCancelar" type="button" class="cancelar" @click="cerrarDialogo">Cancelar</button>
          <FgBoton variante="principal" data-testid="aceptar" @click="aceptar">Instalar {{ pendiente }}</FgBoton>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.pantalla {
  display: flex;
  flex-direction: column;
  gap: 40px;
  max-width: 820px;
  overflow-wrap: anywhere;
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
  min-height: 32px;
}
.volver:hover {
  color: var(--hueso);
}
.bloque {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
.cabeza {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.error {
  margin: 0;
  color: var(--error);
}
.datos {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 14px;
}
.datos > div {
  display: grid;
  grid-template-columns: 110px minmax(0, 1fr);
  gap: 12px;
}
.agentes {
  padding: 18px;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
dt {
  color: var(--hueso-tenue);
}
dd {
  margin: 0;
}
.aviso,
.progreso,
.bloque > .explica {
  margin: 0;
}
.progreso {
  display: flex;
  align-items: center;
  gap: 8px;
}
.progreso:empty {
  display: none;
}
.manual {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 18px;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.manual p {
  margin: 0;
}
.permisos {
  margin: 0;
  padding-left: 20px;
}
.aceptar-permisos {
  align-self: flex-start;
}
.comando {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.comando textarea {
  flex: 1 1 100%;
  min-width: 0;
  padding: 8px 12px;
  resize: none;
  word-break: break-all;
  border: 0;
  border-radius: 10px;
  background: var(--noche);
  color: var(--hueso);
  font: 400 13px ui-monospace, SFMono-Regular, Menlo, monospace;
}
.versiones {
  margin: 0;
  padding: 0;
  list-style: none;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.version {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 18px;
}
.version + .version {
  border-top: 1px solid var(--veta);
}
.linea {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  min-height: 36px;
}
.numero {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.marca {
  padding: 2px 10px;
  border-radius: var(--radio-pildora);
  background: var(--velo);
  color: var(--hueso-suave);
  font-size: 13px;
}
.instalar {
  margin-left: auto;
}
summary {
  width: fit-content;
  min-height: 32px;
  display: flex;
  align-items: center;
  color: var(--hueso-suave);
  font-size: 14px;
  cursor: pointer;
}
summary:hover {
  color: var(--hueso);
}
.notas {
  margin: 4px 0 0;
  max-width: 70ch;
  white-space: pre-wrap;
  font-size: 14px;
  color: var(--hueso-suave);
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
  width: min(460px, 100%);
  padding: 24px;
  border-radius: var(--radio-vidrio);
  background: var(--piedra-alta);
  box-shadow: var(--sombra-vidrio);
}
.dialogo h2,
.dialogo p {
  margin: 0;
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
  font-weight: 550;
  cursor: pointer;
}
.cancelar:hover {
  background: var(--velo-alto);
}
@media (max-width: 760px) {
  .pantalla {
    gap: 28px;
  }
  .instalar {
    margin-left: 0;
  }
}
</style>
