<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { cancelPairing, getAccess, getPairing, listPairings, openPairing } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { AccessRoute, PairingOpened, PairingState } from '@/api/types'
import { copyText } from '@/lib/clipboard'
import { toast } from '@/lib/toasts'
import { useClientsStore } from '@/stores/clients'
import { useLiveStore } from '@/stores/live'
import FgBoton from './FgBoton.vue'

// Emparejar un aparato: abre un código de 6 cifras (10 min, un solo uso) y espera a que el aparato lo
// canjee. El código solo vive aquí: no se guarda ni se registra. Al cerrar el panel, se anula.
// La cuenta atrás va desde que llega el código, no contra `expires_at`: el reloj del navegador puede
// ir desfasado. 600 s es CODE_TTL_S de services/pairing.py (el servidor no manda la duración); el
// margen cubre la ida y vuelta del POST, para no enseñar como válido un código que el servidor ya caducó.
const DURACION_MS = 600_000
const MARGEN_MS = 5_000
const emit = defineEmits<{ cerrar: []; emparejado: [clientId: string, nombre: string | null] }>()

const abierto = shallowRef<PairingOpened | null>(null)
const estado = ref<PairingState | 'abriendo' | 'error'>('abriendo')
const burned = ref(false) // #340: anulado por intentos fallidos en /pair, no por un admin
const error = ref('')
const lleno = ref(false) // 409: ya hay 5 códigos abiertos
// 5.0: lo que concede el código. Siempre conversar; ver el hogar y su estado, si se marca (una tablet
// en la pared). Nunca administrar: un aparato del hogar no tiene persona detrás.
const verHogar = ref(false)
// #457: el puente de Home Assistant es un aparato del hogar de tipo `ha` con su propio permiso
// (`homeassistant:bridge`). El tipo lo fija el código, así que la casilla lo declara aquí. Con él,
// hablar por los aparatos (`home:announce`, #471: el `notify` de Home Assistant).
const puenteHa = ref(false)
// #464: actuar sobre la casa de Home Assistant (`home:control`). Un código no lo propone por sí solo.
const controlarCasa = ref(false)
// #480: ofrecer herramientas al agente (`tools:provide`). Sin marcar por defecto: el gateway concede
// lo aprobado ∩ lo pedido y un aparato que no pide scopes recibe todo lo aprobado, así que marcarla
// por defecto dejaría a cualquier aparato declarar (y quitar a la tele) una familia. El puente de HA no ofrece.
const ofrecerHerramientas = ref(false)
const clients = useClientsStore()
const live = useLiveStore()
// #481: la dirección que se escribe en Home Assistant (no puede descubrir el gateway por la tailnet): la primera
// vía utilizable de /system/access. `url: null` = sin vía recomendable (o no se pudo leer); sin valor, aún no se sabe.
const direccionHa = ref<{ url: string | null; lan: boolean } | undefined>()
// El mDNS no cruza la tailnet: «Descubiertos» solo vale en la LAN, y mientras el gateway se anuncie (en vivo).
const descubiertos = computed(() => direccionHa.value?.lan === true && live.state?.mdns?.state === 'announced')

// Como `access._rank` del gateway, pero sin `protected`: un Cloudflare Access delante no lo atraviesa la integración.
const utilParaHa = (r: AccessRoute): boolean =>
  r.kind === 'public' ? r.status === 'ok' : !['unreachable', 'other_gateway', 'conflict'].includes(r.status)
// Emparejar un `ha` sustituye al anterior (solo hay un puente vivo): el aviso nombra el que hay ahora.
const haEmparejados = computed(() =>
  clients.items.filter((c) => c.client_type === 'ha' && !c.user_id && c.scopes?.includes('homeassistant:bridge')).map((c) => c.name).join(', '),
)
const ahora = ref(performance.now())
let recibido = 0
let fuera = false // el panel ya se cerró o se desmontó
let intento = 0 // cada abrir() y cada pagehide lo suben: un POST de antes anula el código que reciba
let sondeo: ReturnType<typeof setInterval> | undefined
let reloj: ReturnType<typeof setInterval> | undefined

/** Anula el código recibido salvo que ya se haya usado: aunque aquí parezca caducado, puede seguir abierto. */
function anular(): void {
  const p = abierto.value
  abierto.value = null
  if (p && estado.value !== 'used') void cancelPairing(p.id).catch((e) => void siYaSeUso(p, e))
}

/** Recargar o cerrar la pestaña no desmonta el panel: el código se anula con un DELETE que
 * sobrevive a la página (G-r6-1). Si vuelve de la caché del navegador, ofrece otro código.
 * Con el POST de abrir en vuelo (G-r7-2): si la página vuelve de la caché, abrir() anula el código
 * que llegue; si se recarga o se cierra, ya no corre JS y ese código queda abierto hasta 10 min
 * (sin que nadie lo vea). Se anula con «Anular los abiertos» y MAX_FAILED lo protege. */
function alSalirDeLaPagina(): void {
  if (estado.value === 'abriendo') intento++
  const p = abierto.value
  if (!p || estado.value === 'used') return
  abierto.value = null
  estado.value = 'cancelled'
  void cancelPairing(p.id, true).catch(() => undefined)
}

/** G-r7-3: al volver de la caché del navegador con el código a medio abrir, pide otro. */
function alVolverALaPagina(e: PageTransitionEvent): void {
  if (e.persisted && estado.value === 'abriendo' && !fuera) void abrir()
}

/** Con 5 códigos abiertos (p. ej. de pestañas cerradas a destiempo), los anula todos y abre uno. */
async function anularAbiertos(): Promise<void> {
  estado.value = 'abriendo'
  try {
    const abiertos = await listPairings()
    await Promise.all(abiertos.map((p) => cancelPairing(p.id).catch(() => undefined)))
  } catch {
    // abrir() dirá si sigue sin poder
  }
  await abrir()
}

/** El DELETE da 404 si el código ya no estaba abierto: puede que un aparato acabe de canjearlo. */
async function siYaSeUso(p: PairingOpened, e: unknown): Promise<void> {
  if (!(e instanceof ApiError && e.kind === 'not-found')) return
  const r = await getPairing(p.id).catch(() => null)
  if (r?.state !== 'used' || !r.client_id) return
  if (!fuera) return emit('emparejado', r.client_id, r.client_name)
  // Panel ya cerrado: no queda quien escuche el evento.
  toast('ok', `${r.client_name ?? 'El aparato'} ya habla con Fogar`, 'Revisa sus ajustes si quieres cambiarlos.')
  void clients.refresh()
}

/** Solo lee. Si no se puede leer, sale el mismo aviso de «sin dirección» que en la CLI. */
async function cargarDireccionHa(mio: number): Promise<void> {
  const a = await getAccess().catch(() => undefined)
  if (fuera || mio !== intento || !puenteHa.value) return
  const r = a?.routes.find(utilParaHa)
  direccionHa.value = { url: r ? r.url.replace(/\/$/, '') : null, lan: r?.kind === 'lan' }
}

async function abrir(): Promise<void> {
  anular() // «Otro código» no deja el anterior abierto
  direccionHa.value = undefined
  estado.value = 'abriendo'
  const mio = ++intento
  try {
    // Como `fogar-gw pair --type ha`: el puente siempre con conversaciones y lectura del hogar,
    // marque o no «ver el hogar».
    const scopes = puenteHa.value
      ? ['conversations:write', 'home:read', 'homeassistant:bridge', 'home:announce']
      : verHogar.value
        ? ['conversations:write', 'home:read']
        : ['conversations:write']
    if (controlarCasa.value) scopes.push('home:control')
    if (ofrecerHerramientas.value && !puenteHa.value) scopes.push('tools:provide')
    const p = await openPairing(puenteHa.value ? { client_type: 'ha', scopes } : { scopes })
    if (fuera || mio !== intento) {
      void cancelPairing(p.id).catch(() => undefined)
      return
    }
    abierto.value = p
    recibido = performance.now()
    ahora.value = recibido
    estado.value = 'open'
    burned.value = false
    if (puenteHa.value) void cargarDireccionHa(mio)
  } catch (e) {
    if (fuera || mio !== intento) return
    estado.value = 'error'
    lleno.value = e instanceof ApiError && e.kind === 'conflict'
    error.value = lleno.value
      ? 'Ya hay 5 códigos abiertos. Espera a que caduquen o anúlalos.'
      : 'No he podido abrir un código. Prueba otra vez.'
  }
}

/** El permiso va en el código: cambiarlo abre otro y anula el que ya se veía. */
async function cambiarPermiso(): Promise<void> {
  await abrir()
  if (estado.value === 'open') toast('ok', 'Código nuevo', 'Al cambiar el permiso, el anterior ya no vale: usa este.')
}

async function comprobar(): Promise<void> {
  const p = abierto.value
  if (!p || estado.value !== 'open') return
  try {
    const r = await getPairing(p.id)
    if (abierto.value !== p) return // respuesta de un código anterior
    estado.value = r.state
    burned.value = r.burned
    if (r.state === 'used' && r.client_id) emit('emparejado', r.client_id, r.client_name)
  } catch {
    // se reintenta en el siguiente sondeo
  }
}

const restante = computed(() => {
  const p = abierto.value
  if (!p) return 0
  return Math.max(0, Math.round((recibido + DURACION_MS - MARGEN_MS - ahora.value) / 1000))
})
const cuenta = computed(() => `${Math.floor(restante.value / 60)}:${String(restante.value % 60).padStart(2, '0')}`)
const progreso = computed(() => `${Math.min(100, ((restante.value * 1000) / (DURACION_MS - MARGEN_MS)) * 100)}%`)
const codigo = computed(() => abierto.value?.code ?? '')
// Las dos mitades van en dos spans y el hueco lo pone el CSS: al seleccionarlo se copian solo las cifras.
const mitades = computed(() => (estado.value === 'abriendo' ? ['···', '···'] : [codigo.value.slice(0, 3), codigo.value.slice(3)]))

async function copiarCodigo(): Promise<void> {
  if (await copyText(codigo.value)) toast('ok', 'Código copiado')
  else toast('warn', 'No he podido copiarlo', 'Selecciónalo y cópialo con el teclado.')
}

async function cerrar(): Promise<void> {
  fuera = true
  anular()
  emit('cerrar')
}

onMounted(() => {
  window.addEventListener('pagehide', alSalirDeLaPagina)
  window.addEventListener('pageshow', alVolverALaPagina)
  void abrir()
  void clients.refresh() // el aviso de «sustituye al Home Assistant» necesita la lista al día
  sondeo = setInterval(() => void comprobar(), 2000)
  reloj = setInterval(() => {
    ahora.value = performance.now()
    if (estado.value === 'open' && restante.value === 0) estado.value = 'expired'
  }, 1000)
})
onBeforeUnmount(() => {
  window.removeEventListener('pagehide', alSalirDeLaPagina)
  window.removeEventListener('pageshow', alVolverALaPagina)
  clearInterval(sondeo)
  clearInterval(reloj)
  fuera = true
  anular()
})
</script>

<template>
  <section class="emparejar" aria-labelledby="h-emp">
    <div class="cab">
      <h2 id="h-emp" class="fg-h2">Emparejar un aparato</h2>
      <FgBoton tam="sm" @click="cerrar">{{ estado === 'open' ? 'Cancelar' : 'Cerrar' }}</FgBoton>
    </div>
    <template v-if="estado === 'open' || estado === 'abriendo'">
      <p class="fg-suave">Escribe este código en el aparato nuevo, o díselo en voz alta si te lo pide.</p>
      <div class="fila-codigo">
        <p class="codigo" :aria-label="`Código ${codigo.split('').join(' ')}`"><span>{{ mitades[0] }}</span><span>{{ mitades[1] }}</span></p>
        <FgBoton tam="sm" icono="copiar" :disabled="estado !== 'open'" @click="copiarCodigo">Copiar</FgBoton>
      </div>
      <div class="tiempo">
        <div class="pista" aria-hidden="true"><div class="barra" :style="{ width: progreso }" /></div>
        <p class="fg-meta pie"><span>Esperando al aparato…</span><span>caduca en {{ cuenta }}</span></p>
      </div>
      <label class="permiso fg-meta">
        <input v-model="verHogar" type="checkbox" :disabled="estado === 'abriendo'" @change="cambiarPermiso" />
        Que también pueda ver el hogar y su estado (personas, aparatos, servicios). Nunca administrarlo.
      </label>
      <label class="permiso fg-meta">
        <input v-model="controlarCasa" type="checkbox" :disabled="estado === 'abriendo'" @change="cambiarPermiso" />
        Controlar la casa: que pueda encender, apagar y ajustar lo que Home Assistant expone a Assist. Lo delicado (abrir una cerradura, desarmar la alarma) sigue siendo cosa de admins.
      </label>
      <label class="permiso fg-meta">
        <input v-model="ofrecerHerramientas" type="checkbox" :disabled="estado === 'abriendo' || puenteHa" @change="cambiarPermiso" />
        Ofrece herramientas al agente: que pueda declarar lo que sabe hacer (poner Netflix en la tele) para que el agente lo use.
      </label>
      <label class="permiso fg-meta">
        <input v-model="puenteHa" type="checkbox" :disabled="estado === 'abriendo'" @change="cambiarPermiso" />
        Puente de Home Assistant: este código es para la integración de Home Assistant, que habla con Fogar por su propio canal.
      </label>
      <p v-if="puenteHa && haEmparejados" class="fg-meta" data-test="sustituye-ha">
        Sustituye al Home Assistant emparejado ahora ({{ haEmparejados }}): dejará de conectar.
      </p>
      <p v-if="puenteHa && direccionHa" class="fg-meta" data-test="direccion-ha">
        <template v-if="direccionHa.url">
          Dirección en Home Assistant: <strong>{{ direccionHa.url }}</strong><template v-if="descubiertos"> o búscalo en Descubiertos</template>.
        </template>
        <template v-else>Sin dirección recomendable para Home Assistant: mira `fogar-gw access` en el servidor.</template>
      </p>
      <p class="fg-meta nota">El aparato pondrá su nombre y su tipo; después puedes cambiarlos. Un código vale una sola vez.</p>
    </template>
    <template v-else-if="estado === 'expired' || estado === 'cancelled'">
      <p v-if="burned" class="fg-suave" data-test="burned">
        Alguien falló el código varias veces en /pair y se anularon todos los abiertos. Si no has sido tú, mira <code>fogar-gw logs</code> en el servidor para ver de dónde vino, y la auditoría (<code>/home/audit</code>, acción <code>pairing.burn</code>).
      </p>
      <p v-else class="fg-suave">{{ estado === 'cancelled' ? 'El código está anulado: ya no vale.' : 'El código ha caducado sin que ningún aparato lo usara.' }}</p>
      <FgBoton variante="principal" @click="abrir">Otro código</FgBoton>
    </template>
    <template v-else-if="estado === 'error'">
      <p class="fg-suave">{{ error }}</p>
      <FgBoton v-if="lleno" variante="principal" @click="anularAbiertos">Anular los abiertos</FgBoton>
      <FgBoton @click="abrir">Probar otra vez</FgBoton>
    </template>
    <p v-else class="fg-suave">Emparejado.</p>
  </section>
</template>

<style scoped>
.permiso {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.emparejar {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 24px;
  border-radius: var(--radio-vidrio);
  background: rgb(11 16 18 / 0.36);
  -webkit-backdrop-filter: blur(20px) saturate(1.25);
  backdrop-filter: blur(20px) saturate(1.25);
  box-shadow: var(--sombra-vidrio);
}
.emparejar p {
  margin: 0;
}
.cab {
  display: flex;
  align-items: center;
  gap: 12px;
}
.cab h2 {
  flex: 1;
}
.fila-codigo {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 20px;
}
.codigo {
  display: flex;
  gap: 0.35em;
  font: 500 56px/1 var(--font-texto);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.06em;
}
.tiempo {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.pista {
  height: 4px;
  border-radius: 4px;
  background: var(--veta);
}
.barra {
  height: 4px;
  border-radius: 4px;
  background: var(--hueso);
  transition: width 1s linear;
}
.pie {
  display: flex;
  justify-content: space-between;
}
.nota {
  padding-top: 14px;
  border-top: 1px solid var(--veta);
}
</style>
