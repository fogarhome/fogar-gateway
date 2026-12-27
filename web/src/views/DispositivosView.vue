<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { useRouter } from 'vue-router'
import { changeMyPassword, getMe, listMyDevices, retireMyDevice, updateMe } from '@/api/admin'
import type { MyDevice } from '@/api/types'
import { ApiError } from '@/api/http'
import AvisosEn from '@/components/AvisosEn.vue'
import FgBoton from '@/components/FgBoton.vue'
import FgCampo from '@/components/FgCampo.vue'
import FgEstado from '@/components/FgEstado.vue'
import { formatRelative } from '@/lib/format'
import { opcionAvisos } from '@/lib/notifyDevice'
import { toast } from '@/lib/toasts'
import { useSessionStore } from '@/stores/session'

// Dónde tienes la sesión abierta. Retirar uno corta ya sus conexiones y su acceso; sus
// conversaciones se quedan.
const router = useRouter()
const session = useSessionStore()
const items = shallowRef<MyDevice[]>([])
const loaded = ref(false)
const error = ref<string | null>(null)
const retirando = ref<string | null>(null)
// Mi dispositivo de avisos (#407): `undefined` hasta leer /auth/me.
const avisos = ref<string | null | undefined>(undefined)

async function cargar(): Promise<void> {
  try {
    const [lista, me] = await Promise.all([listMyDevices(), getMe()])
    items.value = lista
    avisos.value = me.notify_client_id
    error.value = null
  } catch {
    error.value = 'No pude leer tus dispositivos.'
  } finally {
    loaded.value = true
  }
}
onMounted(cargar)

const ahora = new Date()
const filas = computed(() =>
  items.value.map((d) => ({
    ...d,
    visto: d.last_seen_at ? formatRelative(d.last_seen_at, ahora) : 'Sin conectar todavía',
  })),
)

// Mis avisos solo pueden sonar en uno de mis aparatos activos (el gateway lo comprueba igual).
const opcionesAvisos = computed(() =>
  items.value.flatMap((d) => opcionAvisos(d, d.current ? `${d.name} (este)` : d.name) ?? []),
)
async function guardarAvisos(id: string | null): Promise<void> {
  avisos.value = (await updateMe({ notify_client_id: id })).notify_client_id
}

// Retirar OTRO aparato mío (quitarle el acceso) pide la contraseña actual: con solo un token robado no se
// echa a su dueña. Este navegador (cerrar sesión) no la pide. `pendiente` es el aparato esperando clave.
const pendiente = ref<MyDevice | null>(null)
const clave = ref('')
const errorClave = ref<string | null>(null)

async function retirar(d: MyDevice): Promise<void> {
  if (!d.current) {
    pendiente.value = d
    clave.value = ''
    errorClave.value = null
    return
  }
  if (!window.confirm(`¿Retirar «${d.name}»? Es este navegador: saldrás de la web.`)) return
  retirando.value = d.id
  try {
    await retireMyDevice(d.id)
    session.signOutAll()
    await router.replace('/conectar')
  } catch {
    toast('bad', 'No he podido retirarlo', 'Sigue con acceso. Prueba otra vez.')
  } finally {
    retirando.value = null
  }
}

// Mi contraseña: con la actual. Mis aparatos siguen dentro, salvo si era provisional (solo sigue este).
const actual = ref('')
const nueva = ref('')
const errorNueva = ref<string | null>(null)
const cambiando = ref(false)
const NO_CAMBIA: Record<string, string> = {
  invalid_current_password: 'Esa no es tu contraseña actual.',
  password_unchanged: 'La nueva tiene que ser distinta de la actual.',
  insecure_transport: 'Sin HTTPS no se envía una contraseña desde la red de casa. Entra por HTTPS o desde la tailnet.',
  too_many_attempts: 'Demasiados intentos. Espera un momento y prueba otra vez.',
}
async function cambiarClave(): Promise<void> {
  if (cambiando.value || !actual.value || nueva.value.length < 8) return
  cambiando.value = true
  errorNueva.value = null
  try {
    await changeMyPassword(actual.value, nueva.value)
    actual.value = nueva.value = ''
    toast('ok', 'Contraseña cambiada')
    await cargar() // si era provisional, los demás aparatos ya no están
  } catch (e) {
    errorNueva.value = (e instanceof ApiError && NO_CAMBIA[e.message]) || null
    if (!errorNueva.value) toast('bad', 'No he podido cambiarla', 'Sigue valiendo la de antes. Prueba otra vez.')
  } finally {
    cambiando.value = false
  }
}

async function retirarConClave(): Promise<void> {
  const d = pendiente.value
  if (!d || retirando.value) return
  if (!clave.value) {
    errorClave.value = 'Escribe tu contraseña actual.'
    return
  }
  retirando.value = d.id
  errorClave.value = null
  try {
    await retireMyDevice(d.id, clave.value)
    clave.value = ''
    pendiente.value = null
    toast('ok', `«${d.name}» retirado`)
    // retirarlo lo quita de mis avisos si estaba elegido
    await cargar()
  } catch (e) {
    if (e instanceof ApiError && e.message === 'invalid_current_password') errorClave.value = 'Esa no es tu contraseña actual.'
    else if (e instanceof ApiError && e.kind === 'too-many') errorClave.value = 'Demasiados intentos. Espera un momento y prueba otra vez.'
    else toast('bad', 'No he podido retirarlo', 'Sigue con acceso. Prueba otra vez.')
  } finally {
    retirando.value = null
  }
}
</script>

<template>
  <div class="dispositivos">
    <header>
      <h1 class="fg-h1">Mis dispositivos</h1>
      <p class="fg-sub">
        Donde has entrado con tu cuenta. Lo que hablas desde ellos es tuyo: no aparece en la tele ni en los aparatos del
        hogar.
      </p>
    </header>
    <p v-if="error" class="fg-meta">{{ error }}</p>
    <div v-else-if="filas.length" class="fg-scroll">
      <table class="fg-tabla">
        <thead>
          <tr>
            <th>Dispositivo</th>
            <th class="opcional">Última vez</th>
            <th><span class="fg-solo-lector">Acciones</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="d in filas" :key="d.id">
            <td>
              {{ d.name }}
              <FgEstado v-if="d.current" tono="ok" texto="Este" />
            </td>
            <td class="fg-tenue opcional">{{ d.visto }}</td>
            <td class="accion">
              <FgBoton tam="sm" :ocupado="retirando === d.id" @click="retirar(d)">Retirar</FgBoton>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="loaded" class="fg-meta">No hay ninguno.</p>
    <form v-if="pendiente" class="clave" novalidate @submit.prevent="retirarConClave">
      <p class="fg-suave">«{{ pendiente.name }}» deja de tener acceso y se desconecta ya. Escribe tu contraseña para confirmar.</p>
      <FgCampo v-model="clave" etiqueta="Tu contraseña actual" type="password" autocomplete="current-password" :error="errorClave" />
      <div class="botones">
        <FgBoton type="submit" variante="principal" :ocupado="retirando === pendiente.id">Retirar</FgBoton>
        <FgBoton @click="pendiente = null">Cancelar</FgBoton>
      </div>
    </form>
    <form class="mi-clave" novalidate aria-labelledby="h-clave" @submit.prevent="cambiarClave">
      <h2 id="h-clave" class="fg-h2">Tu contraseña</h2>
      <FgCampo v-model="actual" etiqueta="Contraseña actual" type="password" autocomplete="current-password" />
      <FgCampo v-model="nueva" etiqueta="Contraseña nueva" type="password" autocomplete="new-password" pista="8 caracteres o más. Solo la sabrás tú. Si era una provisional (la de recuperar tu cuenta), tus otros aparatos tendrán que volver a entrar." :error="errorNueva" />
      <div class="botones">
        <FgBoton type="submit" :ocupado="cambiando" :disabled="!actual || nueva.length < 8">Cambiarla</FgBoton>
      </div>
    </form>
    <AvisosEn
      v-if="!error && avisos !== undefined"
      etiqueta="Avisos en…"
      :opciones="opcionesAvisos"
      :elegido="avisos"
      :guardar="guardarAvisos"
    />
  </div>
</template>

<style scoped>
.dispositivos {
  display: flex;
  flex-direction: column;
  gap: 24px;
}
header {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.accion {
  text-align: right;
}
.clave,
.mi-clave {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-width: 420px;
}
.botones {
  display: flex;
  gap: 8px;
}
</style>
