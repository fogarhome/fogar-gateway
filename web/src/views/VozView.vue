<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { getVoice, restartGateway, saveVoice, verifyVoice } from '@/api/voice'
import type { VoiceConfig, VoiceProvider, VoiceResult } from '@/api/voice'
import CampoSecreto from '@/components/CampoSecreto.vue'
import FgBoton from '@/components/FgBoton.vue'
import FgCampo from '@/components/FgCampo.vue'
import FgConfirmar from '@/components/FgConfirmar.vue'
import FgEstado from '@/components/FgEstado.vue'
import FgIcono from '@/components/FgIcono.vue'
import { providerLabel } from '@/lib/labels'
import { toast } from '@/lib/toasts'
import {
  applyChanges,
  buildUpdate,
  formFrom,
  formProblems,
  HTTPS_HINT,
  isCode,
  partText,
  restartError,
  resultText,
  secureTransport,
  turnsOff,
  voiceError,
  waitForRestart,
  type VoiceForm,
} from '@/lib/voz'
import { useSessionStore } from '@/stores/session'

// Ajustes → Voz: where the transcription and the voice come from (Fogar's own services or ElevenLabs),
// their addresses and keys. The gateway never sends a key back; what is typed here goes up once and is
// emptied after saving and on leaving. A change applies when the gateway restarts.
const session = useSessionStore()
const router = useRouter()

const config = ref<VoiceConfig | null>(null)
const form = ref<VoiceForm | null>(null)
const cargando = ref(true)
const errorCarga = ref<string | null>(null)

// Where the voice goes (provider, address, fallback) is the owner's; an admin changes the rest.
const esDueno = computed(() => session.user?.role === 'owner')
// A key does not travel in clear over the LAN (the gateway refuses it too: 403 insecure_transport).
const secretosOk = secureTransport(window.location)
const OWNER_NOTE_ID = 'voz-nota-dueno'
// Owner-gated controls point at the note that says why they are disabled.
const descDueno = computed(() => (esDueno.value ? undefined : OWNER_NOTE_ID))

const editandoStt = ref(false)
const editandoTts = ref(false)
const editandoEleven = ref(false)

const ocupado = ref<'comprobar' | 'guardar' | null>(null)
const error = ref<string | null>(null)
const resultados = ref<{ modo: 'comprobar' | 'guardar'; ok: boolean; partes: VoiceResult[] } | null>(null)
const confirmar = ref<'apagar' | 'reiniciar' | null>(null)
const reiniciando = ref(false)
const errorReinicio = ref<string | null>(null)
let cancelado = false

const sinArchivo = computed(() => config.value !== null && config.value.etag === null)
const problemas = computed(() => (form.value ? formProblems(form.value) : {}))
const cambios = computed(() => (config.value && form.value ? buildUpdate(config.value, form.value, secretosOk) : {}))
const hayCambios = computed(() => Object.keys(cambios.value).length > 0)
const puede = computed(() => hayCambios.value && Object.keys(problemas.value).length === 0 && ocupado.value === null && !reiniciando.value)
const apagados = computed(() => (config.value ? turnsOff(config.value, cambios.value) : []))

const PROVEEDORES: VoiceProvider[] = ['fogar', 'elevenlabs', 'off']
const proveedor = (kind: 'stt' | 'tts', p: VoiceProvider): string => providerLabel(kind, p)

function limpiarSecretos(): void {
  if (form.value) form.value = { ...form.value, sttToken: '', ttsToken: '', elevenlabsKey: '' }
  editandoStt.value = editandoTts.value = editandoEleven.value = false
}

function salir(): void {
  session.signOut()
  void router?.replace('/conectar')
}

/** The text of a failure; a 401 signs out instead (like Casa and Dispositivos) and has none. */
function fallo(e: unknown, text: (e: unknown) => string = voiceError): string | null {
  if (isCode(e, 'unauthorized')) {
    salir()
    return null
  }
  return text(e)
}

function poner(c: VoiceConfig): void {
  config.value = c
  form.value = formFrom(c)
  editandoStt.value = editandoTts.value = editandoEleven.value = false
}

/** `true` when the saved config was read and is on screen. */
async function cargar(): Promise<boolean> {
  try {
    poner(await getVoice())
    errorCarga.value = null
    return true
  } catch (e) {
    errorCarga.value = fallo(e)
    return false
  } finally {
    cargando.value = false
  }
}
onMounted(() => void cargar())
onBeforeUnmount(() => {
  cancelado = true
  limpiarSecretos()
})

const INVALIDO = 'Algún valor no es válido. Revisa los campos.'

async function comprobar(): Promise<void> {
  if (!puede.value) return
  ocupado.value = 'comprobar'
  error.value = null
  resultados.value = null
  try {
    // The keys stay typed: «Guardar» is the usual next step and verifies again.
    const r = await verifyVoice(cambios.value)
    if (r.kind === 'results') resultados.value = { modo: 'comprobar', ok: r.ok, partes: r.results }
    else error.value = INVALIDO
  } catch (e) {
    error.value = fallo(e)
  } finally {
    ocupado.value = null
  }
}

function guardar(): void {
  if (!puede.value || sinArchivo.value) return
  if (apagados.value.length) confirmar.value = 'apagar'
  else void enviar()
}

async function enviar(): Promise<void> {
  confirmar.value = null
  const c = config.value
  if (!c?.etag || ocupado.value !== null) return
  ocupado.value = 'guardar'
  error.value = null
  resultados.value = null
  const mios = cambios.value // what this person changed, against the config they were looking at
  try {
    const r = await saveVoice(mios, c.etag)
    if (r.kind === 'saved') {
      poner(r.config)
      if (r.changed.length) toast('ok', 'Cambios guardados', 'Se aplican al reiniciar el gateway.')
      else toast('ok', 'Nada que cambiar', 'Lo guardado ya es esto.')
    } else if (r.kind === 'refused') {
      resultados.value = { modo: 'guardar', ok: false, partes: r.results }
    } else {
      error.value = INVALIDO
    }
  } catch (e) {
    // Someone else saved meanwhile: show what is there now, with this person's edits kept on top.
    if (isCode(e, 'config_changed') && (await cargar()) && form.value) form.value = applyChanges(form.value, mios)
    error.value = fallo(e)
  } finally {
    limpiarSecretos() // whatever happened, the keys that went up are not kept
    ocupado.value = null
  }
}

async function reiniciar(): Promise<void> {
  confirmar.value = null
  if (reiniciando.value) return
  reiniciando.value = true
  errorReinicio.value = null
  try {
    await restartGateway()
  } catch (e) {
    errorReinicio.value = fallo(e, restartError)
    reiniciando.value = false
    return
  }
  try {
    const nueva = await waitForRestart(getVoice, { cancelled: () => cancelado })
    if (cancelado) return
    if (nueva) {
      poner(nueva)
      toast('ok', 'Gateway reiniciado', 'La voz ya usa lo guardado.')
    } else {
      errorReinicio.value = 'El gateway no ha vuelto; revisa «fogar-gw status».'
    }
  } catch (e) {
    errorReinicio.value = fallo(e) // only a 401 gets here: the session is gone
  } finally {
    reiniciando.value = false
  }
}

const resumen = computed(() => {
  const r = resultados.value
  if (!r) return ''
  if (r.modo === 'guardar') return 'No se ha guardado nada: algo no ha pasado la comprobación.'
  return r.ok ? 'Todo responde. Guarda para aplicarlo.' : 'Algo no ha pasado la comprobación.'
})
</script>

<template>
  <div class="pantalla">
    <header class="titulo">
      <RouterLink to="/ajustes" class="volver fg-meta"><FgIcono nombre="izquierda" :tam="16" />Ajustes</RouterLink>
      <h1 class="fg-h1">Voz</h1>
      <p class="fg-sub">De dónde sale la transcripción y la voz de Fogar, en qué dirección están y con qué claves.</p>
    </header>

    <p v-if="cargando" class="fg-meta">Leyendo la configuración…</p>
    <div v-if="errorCarga" class="bloque">
      <p class="error" role="alert" data-testid="error-carga">{{ errorCarga }}</p>
      <FgBoton tam="sm" class="reintentar" @click="cargar">Reintentar</FgBoton>
    </div>

    <template v-if="config && form">
      <div v-if="config.pending_restart || reiniciando" class="aviso" role="status" data-testid="reinicio">
        <template v-if="reiniciando">Reiniciando el gateway… vuelve en unos segundos.</template>
        <template v-else>
          <span>Cambios guardados: se aplican al reiniciar.</span>
          <FgBoton tam="sm" variante="principal" data-testid="reiniciar" @click="confirmar = 'reiniciar'">Reiniciar ahora</FgBoton>
        </template>
      </div>
      <p v-if="errorReinicio" class="error" role="alert" data-testid="error-reinicio">{{ errorReinicio }}</p>

      <p v-if="!esDueno" :id="OWNER_NOTE_ID" class="nota" data-testid="nota-dueno">Solo el dueño puede cambiar el servicio o la dirección.</p>
      <p v-if="!secretosOk" class="nota" data-testid="nota-https">
        Para cambiar claves, entra por HTTPS (<code>fogar-gw access setup</code>) o entra por la dirección *.ts.net del tailnet.
      </p>
      <p v-if="sinArchivo" class="nota" data-testid="nota-archivo">
        Este gateway no tiene config.env (¿Docker?): la voz se cambia en el .env de compose.
      </p>

      <form class="ajustes" novalidate @submit.prevent="guardar">
        <fieldset class="seccion" data-testid="seccion-stt" :disabled="reiniciando || ocupado !== null">
          <legend class="fg-h2">Transcripción</legend>
          <div class="campo-select">
            <label for="voz-stt">Servicio</label>
            <select id="voz-stt" v-model="form.sttProvider" :disabled="!esDueno" :aria-describedby="descDueno">
              <option v-for="p in PROVEEDORES" :key="p" :value="p">{{ proveedor('stt', p) }}</option>
            </select>
          </div>
          <template v-if="form.sttProvider === 'fogar'">
            <FgCampo v-model="form.sttUrl" etiqueta="Dirección" pista="host:puerto, como 127.0.0.1:8003" :error="problemas.sttUrl" :disabled="!esDueno" :describedby="descDueno" data-testid="stt-url" />
            <CampoSecreto
              v-model="form.sttToken"
              v-model:editando="editandoStt"
              etiqueta="Clave"
              :guardada="config.stt.token_set"
              :disabled="!secretosOk"
              :motivo="HTTPS_HINT"
              data-testid="stt-clave"
            />
          </template>
          <p v-if="form.sttProvider === 'elevenlabs'" class="nota" data-testid="elevenlabs-stt-aviso">
            Con ElevenLabs, el audio sale de casa y lo factura tu cuenta de ElevenLabs.
          </p>
          <template v-if="form.sttProvider !== 'off'">
            <FgCampo
              v-model="form.endpointing"
              etiqueta="Pausa para cortar (ms)"
              inputmode="numeric"
              pista="Cuánto silencio cierra una frase: 0 lo apaga, o de 200 a 10000."
              :error="problemas.endpointing"
              data-testid="endpointing"
            />
          </template>
          <div v-if="form.sttProvider === 'fogar'" class="reserva">
            <label class="opcion">
              <input v-model="form.fallback" type="checkbox" data-testid="reserva" :disabled="!esDueno" :aria-describedby="descDueno" />Si falla, usar ElevenLabs
            </label>
            <p class="nota" data-testid="reserva-aviso">
              Con la reserva, el audio sale de casa hacia ElevenLabs y lo factura tu cuenta de ElevenLabs.
            </p>
          </div>
          <!-- Live captions (TRANSCRIBER_PARTIALS): not owner-gated, an admin changes it too. -->
          <div v-if="form.sttProvider === 'fogar'" class="reserva">
            <label class="opcion">
              <input v-model="form.partials" type="checkbox" data-testid="partials" aria-describedby="voz-partials-ayuda" />Subtítulos en vivo
            </label>
            <p id="voz-partials-ayuda" class="nota" data-testid="partials-ayuda">Muestra el texto mientras hablas. Apagado: el texto llega al hacer una pausa.</p>
          </div>
        </fieldset>

        <fieldset class="seccion" data-testid="seccion-tts" :disabled="reiniciando || ocupado !== null">
          <legend class="fg-h2">Voz de Fogar</legend>
          <div class="campo-select">
            <label for="voz-tts">Servicio</label>
            <select id="voz-tts" v-model="form.ttsProvider" :disabled="!esDueno" :aria-describedby="descDueno">
              <option v-for="p in PROVEEDORES" :key="p" :value="p">{{ proveedor('tts', p) }}</option>
            </select>
          </div>
          <template v-if="form.ttsProvider === 'fogar'">
            <FgCampo v-model="form.ttsUrl" etiqueta="Dirección" pista="host:puerto, como 127.0.0.1:8005" :error="problemas.ttsUrl" :disabled="!esDueno" :describedby="descDueno" data-testid="tts-url" />
            <CampoSecreto
              v-model="form.ttsToken"
              v-model:editando="editandoTts"
              etiqueta="Clave"
              :guardada="config.tts.token_set"
              :disabled="!secretosOk"
              :motivo="HTTPS_HINT"
              data-testid="tts-clave"
            />
          </template>
          <p v-if="form.ttsProvider === 'elevenlabs'" class="nota" data-testid="elevenlabs-tts-aviso">
            Con ElevenLabs, lo que Fogar dice sale de casa y lo factura tu cuenta de ElevenLabs.
          </p>
        </fieldset>

        <fieldset class="seccion" data-testid="seccion-elevenlabs" :disabled="reiniciando || ocupado !== null">
          <legend class="fg-h2">ElevenLabs</legend>
          <p class="nota">Una sola clave sirve para transcribir, para la voz y para la reserva.</p>
          <CampoSecreto
            v-model="form.elevenlabsKey"
            v-model:editando="editandoEleven"
            etiqueta="Clave de API"
            :guardada="config.elevenlabs.api_key_set"
            :disabled="!secretosOk"
            :motivo="HTTPS_HINT"
            data-testid="el-clave"
          />
          <FgCampo v-model="form.elevenlabsVoice" etiqueta="Voz por defecto" pista="El identificador de la voz que usa Fogar para hablar." data-testid="el-voz" />
        </fieldset>

        <div v-if="resultados" class="resultados" data-testid="resultados" role="status">
          <p class="resumen">{{ resumen }}</p>
          <ul>
            <li v-for="r in resultados.partes" :key="r.part">
              <FgEstado :tono="r.ok ? 'ok' : 'bad'" :texto="`${partText(r.part)}: ${resultText(r)}`" />
            </li>
          </ul>
        </div>
        <p v-if="error" class="error" role="alert" data-testid="error">{{ error }}</p>

        <div class="acciones">
          <FgBoton :ocupado="ocupado === 'comprobar'" :disabled="!puede" data-testid="comprobar" @click="comprobar">Comprobar</FgBoton>
          <FgBoton type="submit" variante="principal" :ocupado="ocupado === 'guardar'" :disabled="!puede || sinArchivo" data-testid="guardar">Guardar</FgBoton>
          <span v-if="!hayCambios" class="fg-meta">Sin cambios.</span>
        </div>
      </form>
    </template>

    <FgConfirmar v-if="confirmar === 'apagar'" titulo="¿Desactivar la voz?" aceptar="Desactivar y guardar" @aceptar="enviar" @cancelar="confirmar = null">
      <template v-if="apagados.includes('stt') && apagados.includes('tts')">Sin transcripción los aparatos no podrán hablarle a Fogar, y sin voz Fogar no habla: solo quedará el texto.</template>
      <template v-else-if="apagados.includes('stt')">Sin transcripción, los aparatos no podrán hablarle a Fogar por voz.</template>
      <template v-else>Sin voz, Fogar no habla: las respuestas saldrán solo en texto.</template>
    </FgConfirmar>
    <FgConfirmar v-if="confirmar === 'reiniciar'" titulo="¿Reiniciar el gateway?" aceptar="Reiniciar" @aceptar="reiniciar" @cancelar="confirmar = null">
      Se cortarán las conversaciones y la voz abiertas unos segundos.
    </FgConfirmar>
  </div>
</template>

<style scoped>
.pantalla {
  display: flex;
  flex-direction: column;
  gap: 28px;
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
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.error {
  margin: 0;
  color: var(--error);
}
.nota {
  margin: 0;
  font-size: 13px;
  color: var(--hueso-tenue);
}
.aviso {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  border-radius: var(--radio-bloque);
  background: var(--piedra-alta);
}
.ajustes {
  display: flex;
  flex-direction: column;
  gap: 28px;
}
.seccion {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.seccion legend {
  padding: 0 0 12px;
}
.campo-select {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.campo-select label {
  font-size: 14px;
  font-weight: 550;
}
.campo-select select {
  height: 44px;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
}
.reserva {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.opcion {
  display: inline-flex;
  align-items: center;
  align-self: flex-start;
  gap: 10px;
  min-height: 44px;
  padding: 0 16px;
  border-radius: var(--radio-nodo);
  background: var(--piedra);
  cursor: pointer;
}
.opcion input {
  width: 18px;
  height: 18px;
  margin: 0;
  accent-color: var(--hueso);
}
.resultados {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 18px;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.resultados p {
  margin: 0;
}
.resultados ul {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.resumen {
  font-weight: 550;
}
.acciones {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
</style>
