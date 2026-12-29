<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, ApiError } from '@/api/http'
import FgBoton from '@/components/FgBoton.vue'
import FgCampo from '@/components/FgCampo.vue'
import FondoVivo from '@/components/FondoVivo.vue'
import LineaViva from '@/components/LineaViva.vue'
import { deviceName, installationId } from '@/lib/device'
import { type Permission, type SessionUser, useSessionStore } from '@/stores/session'

// Cada persona entra con su cuenta (4.0). Este navegador pasa a ser uno de sus dispositivos.
const router = useRouter()
const session = useSessionStore()

const usuario = ref('')
const clave = ref('')
const recordar = ref(false)
// La contraseña la puso otra persona (al darte de alta o al recuperarla): aquí eliges la tuya.
const eligeOtra = ref(false)
const nueva = ref('')
const repite = ref('')
const error = ref<string | null>(null)
const ocupado = ref(false)

const MENSAJES: Partial<Record<ApiError['kind'], string>> = {
  unauthorized: 'Usuario o contraseña incorrectos.',
  'too-many': 'Demasiados intentos. Espera un poco y vuelve a probar.',
  network: 'No llego al gateway. Comprueba que está encendido y en esta dirección.',
}
const PROHIBIDO: Record<string, string> = {
  insecure_transport:
    'Sin HTTPS no se envía una contraseña desde la red de casa: iría en claro. Entra por HTTPS (fogar-gw access setup) o desde la tailnet.',
  password_change_required: 'Esta contraseña te la dieron para entrar la primera vez. Elige ahora la tuya.',
  password_change_on_device:
    'Antes de entrar aquí, cambia tu contraseña desde un aparato donde ya hayas entrado (Mis dispositivos → Tu contraseña). Si no tienes ninguno, pide al dueño una provisional: fogar-gw users reset-password en el ordenador del gateway.',
}
const DIFERENTE = 'La nueva tiene que ser distinta de la que te dieron.'

function motivo(e: unknown): string | undefined {
  if (!(e instanceof ApiError)) return undefined
  if (e.kind === 'forbidden') return PROHIBIDO[e.message]
  if (e.message === 'password_unchanged') return DIFERENTE
  return MENSAJES[e.kind]
}

interface Login {
  client_id: string
  token: string
  user: SessionUser
  /** Lo concedido: lo pedido, recortado al rol. */
  permissions?: Permission[]
}

async function entrar(): Promise<void> {
  if (ocupado.value) return
  if (!usuario.value.trim() || !clave.value) {
    error.value = 'Escribe tu usuario y tu contraseña.'
    return
  }
  if (eligeOtra.value && (nueva.value.length < 8 || nueva.value !== repite.value)) {
    error.value = nueva.value.length < 8 ? 'La tuya, de 8 caracteres o más.' : 'Las dos no coinciden.'
    return
  }
  ocupado.value = true
  error.value = null
  try {
    const r = await api<Login>('/auth/login', {
      token: null,
      method: 'POST',
      body: JSON.stringify({
        username: usuario.value.trim(),
        password: clave.value,
        device_name: deviceName(navigator.userAgent),
        installation_id: installationId(),
        client_type: 'web',
        capabilities: ['screen'],
        // Pide todo: el gateway lo recorta al rol de la persona (5.0, #410).
        scopes: ['conversations:write', 'home:admin', 'home:control', 'home:announce'],
        ...(eligeOtra.value ? { new_password: nueva.value } : {}),
      }),
    })
    clave.value = nueva.value = repite.value = ''
    eligeOtra.value = false
    session.signIn(r.token, r.client_id, r.user, recordar.value, r.permissions ?? [])
    await router.replace(session.inicio)
  } catch (e) {
    if (e instanceof ApiError && e.message === 'password_change_required') eligeOtra.value = true
    error.value = motivo(e) || 'Algo ha fallado al entrar. Prueba otra vez.'
  } finally {
    ocupado.value = false
  }
}
</script>

<template>
  <div class="conectar">
    <section class="marca" aria-label="Fogar">
      <FondoVivo :calor="0.45" :humo="0.9" />
      <div class="linea"><LineaViva etiqueta="Fogar" /></div>
      <p class="fg-suave lema">El gateway de tu casa. Desde aquí hablas con Fogar y, si eres quien lo cuida, ves si todo responde.</p>
    </section>
    <main class="lado">
      <form novalidate @submit.prevent="entrar">
        <div class="intro">
          <h1 class="fg-h1">Hola. Entra con tu cuenta.</h1>
          <p class="fg-suave">
            Cada persona de casa tiene la suya. ¿Aún no hay ninguna? Crea la del dueño en el gateway con
            <code>fogar-gw users add USERNAME --role owner</code>.
          </p>
        </div>
        <FgCampo v-model="usuario" etiqueta="Usuario" autocomplete="username" />
        <FgCampo v-model="clave" etiqueta="Contraseña" type="password" autocomplete="current-password" :error="eligeOtra ? null : error" />
        <template v-if="eligeOtra">
          <FgCampo v-model="nueva" etiqueta="Tu contraseña nueva" type="password" autocomplete="new-password" pista="8 caracteres o más. Solo la sabrás tú." />
          <FgCampo v-model="repite" etiqueta="Repítela" type="password" autocomplete="new-password" :error="error" />
        </template>
        <label class="recordar">
          <input v-model="recordar" type="checkbox" role="switch" />
          <span>Recordar en este navegador</span>
        </label>
        <FgBoton type="submit" variante="principal" class="entrar" :ocupado="ocupado">Entrar</FgBoton>
      </form>
    </main>
  </div>
</template>

<style scoped>
.conectar {
  min-height: 100vh;
  display: flex;
  flex-wrap: wrap;
  overflow: hidden;
}
.marca {
  position: relative;
  flex: 1 1 520px;
  min-height: 420px;
  padding: 64px 72px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 48px;
}
.marca :deep(.fondo) {
  inset: -10% -20% -30% -30%;
  width: 150%;
  height: 140%;
}
.linea {
  position: relative;
  width: min(520px, 100%);
  margin-left: -6%;
}
.lema {
  position: relative;
  margin: 0;
  max-width: 380px;
  font-size: 14px;
}
.lado {
  position: relative;
  flex: 1 1 440px;
  padding: 64px 72px;
  display: flex;
  align-items: center;
}
form {
  width: 100%;
  max-width: 420px;
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.intro {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.intro p {
  margin: 0;
}
.intro code {
  color: var(--hueso);
}
.recordar {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 44px;
  color: var(--hueso-suave);
  cursor: pointer;
}
.recordar input {
  appearance: none;
  position: relative;
  flex: none;
  width: 40px;
  height: 24px;
  margin: 0;
  border-radius: 999px;
  background: var(--piedra-alta);
  box-shadow: inset 0 0 0 1px var(--veta);
  cursor: pointer;
  transition: background-color var(--t-rapido) ease;
}
.recordar input::after {
  content: '';
  position: absolute;
  top: 3px;
  left: 3px;
  width: 18px;
  height: 18px;
  border-radius: 999px;
  background: var(--hueso-suave);
  transition:
    transform var(--t-base) var(--ease-out),
    background-color var(--t-rapido) ease;
}
.recordar input:checked {
  background: var(--hueso);
}
.recordar input:checked::after {
  transform: translateX(16px);
  background: var(--noche);
}
.entrar {
  height: 48px;
  font-size: 16px;
}
@media (max-width: 760px) {
  .marca {
    min-height: 0;
    padding: 32px 16px 8px;
    gap: 16px;
  }
  .linea {
    width: 260px;
  }
  .lema {
    display: none;
  }
  .lado {
    padding: 8px 16px 40px;
  }
}
</style>
