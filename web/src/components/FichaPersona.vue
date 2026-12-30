<script setup lang="ts">
import { computed, onMounted, ref, useTemplateRef, watch } from 'vue'
import { createUser, deleteClient, deleteUser, getAgentModels, retryAgent, updateUser } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { AgentExecution, AgentModels, ClientResponse, UserInput, UserRow } from '@/api/types'
import { estadoPropio } from '@/lib/agentePropio'
import { finDePlazo } from '@/lib/baja'
import { dondeEjecuta } from '@/lib/ejecucion'
import { recuperarFoco } from '@/lib/foco'
import { comoRol, diferencia, enumerar, intentar, puede, rolDe, type Yo } from '@/lib/roles'
import { toast } from '@/lib/toasts'
import { useSessionStore } from '@/stores/session'
import AgentesPersona from './AgentesPersona.vue'
import BarraGuardar from './BarraGuardar.vue'
import FgBoton from './FgBoton.vue'
import FgCampo from './FgCampo.vue'
import FgConfirmar from './FgConfirmar.vue'
import FgEstado from './FgEstado.vue'
import ReglasCasa from './ReglasCasa.vue'

// Una persona (sin `persona`, el alta). Nada se guarda hasta «Guardar», que dice antes qué cambia.
const props = defineProps<{
  yo: Yo
  persona?: UserRow
  /** Con qué rol se abre, sin guardar: quien llega desde «Pasar a alguien a este rol». */
  rolInicial?: string
  agentes: string[] | null
  /** Dónde ejecuta el agente que la atiende; sin él, no se sabe. */
  ejecucion?: AgentExecution
  aparatos: ClientResponse[] | null
  /** Del id de un agente a su nombre. */
  nombrar: (id: string) => string
  /** El hogar tiene (o puede tener) una tele: su mando no va con la cuenta de nadie. */
  hayTele?: boolean
}>()
const sucio = defineModel<boolean>('sucio', { required: true })
const emit = defineEmits<{ guardado: [id: string]; cambiado: []; descartar: []; rol: [id: string] }>()
const session = useSessionStore()

// Como estaba al abrir: se manda solo lo que cambió quien mira, no lo que cambie otro mientras.
const antes = props.persona
const soy = antes?.id === props.yo.id
const toca = computed(() => !props.persona || soy || props.yo.toca(props.persona))
const usuario = ref('')
const clave = ref('')
const nombre = ref(antes?.display_name ?? '')
const rol = ref(props.rolInicial ?? (antes ? rolDe(antes) : 'member'))
const susAgentes = ref<string[] | null | undefined>(antes ? antes.allowed_agents : undefined)
const suAgente = ref<string | null>(antes?.agent ?? null)
const ocupado = ref(false)
// Al dar de alta: un agente nuevo, cerrado, que crea Fogar (lo recomendado), o de los que ya hay.
// Crear uno pide «Crear, cambiar y eliminar agentes» (el gateway da 403 sin él).
const propio = ref(!antes && props.yo.tiene('agents'))
const nombreAgente = ref('')
const pideNombre = ref(false) // el suyo ya existía en OpenClaw: que elija otro
const modelos = ref<AgentModels>({ default: null, models: [] })
const modelo = ref<string | null>(null)
onMounted(async () => {
  if (antes) return
  try {
    modelos.value = await getAgentModels()
    modelo.value = modelos.value.default
  } catch {
    // Sin OpenClaw no hay entre qué elegir: el agente se creará con el modelo que tenga por defecto.
  }
})
const comunes = computed(() => props.persona?.allowed_agents?.filter((a) => a !== props.persona?.own_agent?.id) ?? [])
const conPropio = computed(() => !antes && propio.value && rol.value !== 'owner')

const cambiaRol = computed(() => !antes || rol.value !== rolDe(antes))
const roles = computed(() => {
  const da = !antes || (!soy && props.yo.quita(antes) && props.yo.tiene('roles')) ? props.yo.daRoles() : []
  const suyo = props.yo.rol(rol.value)
  return suyo && !da.includes(suyo) ? [suyo, ...da] : da
})
// Un dueño los tenía todos: al dejar de serlo se eligen.
const eraDueno = antes?.role === 'owner'
watch(rol, (r, viejo) => {
  if (eraDueno && viejo === 'owner') susAgentes.value = undefined
  if (eraDueno && r === 'owner') susAgentes.value = null
})
if (eraDueno && rol.value !== 'owner') susAgentes.value = undefined

const cambio = computed<UserInput>(() => {
  const r = props.yo.rol(rol.value)
  const c: UserInput = {}
  if (nombre.value.trim() !== (antes?.display_name ?? '')) c.display_name = nombre.value.trim()
  if (cambiaRol.value && r) Object.assign(c, comoRol(r))
  if (conPropio.value) {
    const id = nombreAgente.value.trim()
    c.own_agent = { ...(id && { id }), ...(modelo.value && { model: modelo.value }) }
  } else if (rol.value !== 'owner' && (!antes || JSON.stringify([susAgentes.value, suAgente.value]) !== JSON.stringify([antes.allowed_agents, antes.agent]))) {
    c.allowed_agents = susAgentes.value
    if (susAgentes.value) c.agent = suAgente.value
  } else if (!antes) c.allowed_agents = null
  return c
})
const falta = computed(() => {
  const sinAgentes = susAgentes.value === undefined ? 'elegir qué agentes puede usar' : susAgentes.value?.length === 0 ? 'marcar al menos un agente' : ''
  return enumerar(
    [
      !nombre.value.trim() && 'el nombre',
      !antes && !/^[\w.-]+$/.test(usuario.value.trim()) && 'un usuario con letras sin acentos, cifras, punto o guion',
      !antes && clave.value.length < 8 && 'una contraseña de 8 caracteres o más',
      rol.value !== 'owner' && !conPropio.value && sinAgentes,
      conPropio.value && pideNombre.value && !/^[A-Za-z0-9][\w-]*$/.test(nombreAgente.value.trim()) && 'otro nombre para su agente',
    ].filter((x) => typeof x === 'string' && x !== '') as string[],
  )
})
const hayCambios = computed(() => !antes || Object.keys(cambio.value).length > 0)
watch(
  () => (antes ? hayCambios.value : Boolean(nombre.value || usuario.value || clave.value)),
  (si) => (sucio.value = si),
  { immediate: true },
)

const aviso = computed(() => {
  if (falta.value) return `Falta ${falta.value}.`
  const r = props.yo.rol(rol.value)
  if (!antes) return `${nombre.value.trim()} entrará como «${r?.name}». Dile la contraseña en persona: solo sirve para entrar la primera vez, y entonces elegirá la suya.`
  if (!cambiaRol.value) return 'Cambios sin guardar.'
  const como = diferencia(props.yo.rol(rolDe(antes))?.permissions ?? [], r?.permissions ?? [], props.yo.datos.permissions)
  return `${antes.display_name} pasa a «${r?.name}». ${como}`
})

async function guardar(): Promise<void> {
  if (falta.value) return
  let id = antes?.id
  const mandar = async () => {
    if (antes) await updateUser(antes.id, cambio.value)
    else {
      try {
        id = (await createUser({ username: usuario.value.trim(), password: clave.value, ...cambio.value })).id
      } catch (e) {
        if (e instanceof ApiError && e.message === 'agent_name_taken') pideNombre.value = true
        throw e
      }
    }
  }
  if (await intentar(ocupado, mandar, antes ? 'Guardado' : `${nombre.value.trim()} ya puede entrar${conPropio.value ? '; preparo su agente' : ''}`)) emit('guardado', id!)
}

// Lo que se hace al momento, sin pasar por «Guardar».
const PENDIENTE = {
  at_login: 'Elegirá su contraseña la próxima vez que entre',
  from_device: 'Tiene que cambiar su contraseña desde un aparato donde ya entró',
} as const
const MANDO = 'El mando de la tele no va con su cuenta: si tenía uno, quítalo desde la tele.'
async function activar(si: boolean): Promise<void> {
  if (await intentar(ocupado, () => updateUser(antes!.id, { is_active: si }), si ? 'Ya puede entrar otra vez' : 'Ya no puede entrar')) {
    if (!si && props.hayTele) toast('warn', 'Su mando de la tele sigue valiendo', MANDO)
    emit('cambiado')
  }
}
async function reintentar(): Promise<void> {
  if (await intentar(ocupado, () => retryAgent(antes!.id), 'En ello')) emit('cambiado')
}
const raiz = useTemplateRef<HTMLElement>('raiz')
const dando = ref(false) // de baja
const pide = ref<{ aparato?: ClientResponse } | null>(null)
async function confirmar(): Promise<void> {
  const aparato = pide.value?.aparato
  pide.value = null
  if (aparato) {
    if (await intentar(ocupado, () => deleteClient(aparato.id), `«${aparato.name}» quitado`)) emit('cambiado')
    return
  }
  const titulo = raiz.value?.querySelector('h2') ?? null
  dando.value = true
  void recuperarFoco(null, () => titulo) // el botón se apaga mientras tanto
  if (await intentar(ocupado, () => deleteUser(antes!.id), `${antes!.display_name} está de baja`)) {
    ocupado.value = true // hasta que la vista relea y enseñe cómo recuperarla
    return emit('guardado', antes!.id)
  }
  dando.value = false
  await recuperarFoco(titulo, () => raiz.value?.querySelector('[data-testid=baja]'))
}
</script>

<template>
  <div ref="raiz" class="ficha">
    <div>
      <h2 class="nombre" tabindex="-1">{{ persona ? persona.display_name : 'Añadir una persona' }}</h2>
      <p v-if="persona" class="fg-meta">
        Entra como «{{ persona.username }}»<template v-if="persona.effective_agent"> · la atiende «{{ nombrar(persona.effective_agent) }}»{{ persona.agent_shared ? ', compartido' : '' }}</template><template v-if="!persona.is_active"> · Desactivada, no puede entrar</template><template v-if="persona.must_change_password"> · {{ PENDIENTE[persona.must_change_password] }}</template>
      </p>
      <p v-if="ejecucion" class="fg-meta" data-testid="ejecucion">Dónde ejecuta «{{ nombrar(ejecucion.agent) }}»: {{ dondeEjecuta(ejecucion).toLowerCase() }}</p>
    </div>

    <template v-if="!persona">
      <FgCampo v-model="nombre" etiqueta="Nombre" />
      <FgCampo v-model="usuario" etiqueta="Usuario para entrar" autocomplete="off" />
      <FgCampo v-model="clave" etiqueta="Contraseña" type="password" autocomplete="new-password" />
    </template>

    <section>
      <h3>Qué puede hacer</h3>
      <label v-if="roles.length > 1" class="campo">
        Rol
        <select v-model="rol" data-testid="rol">
          <option v-for="r in roles" :key="r.id" :value="r.id">{{ r.name }}</option>
        </select>
      </label>
      <p v-else class="fuerte">{{ yo.rol(rol)?.name ?? 'Un rol que ya no existe' }}</p>
      <p class="fg-suave">{{ puede(yo.rol(rol), yo.datos.permissions) }}</p>
      <p v-if="soy" class="fg-meta">Tu propio rol y tus agentes los cambia otra persona.</p>
      <p v-else-if="!toca" class="fg-meta">Puede más que tú: solo la cambia un dueño o alguien que pueda lo mismo.</p>
      <div v-if="persona && yo.rol(rol)"><FgBoton tam="sm" @click="emit('rol', rol)">Ver este rol</FgBoton></div>
    </section>

    <section v-if="persona?.own_agent" data-testid="agente-propio">
      <h3>Su agente</h3>
      <p>«{{ nombrar(persona.own_agent.id) }}», solo suyo y sin terminal<template v-if="comunes.length">. También usa «{{ enumerar(comunes.map(nombrar)) }}», común</template></p>
      <p aria-live="polite"><FgEstado v-bind="estadoPropio(persona.own_agent)" /></p>
      <div v-if="toca && !soy && persona.own_agent.reason">
        <FgBoton tam="sm" :ocupado="ocupado" @click="reintentar">{{ persona.own_agent.reason === 'agent_changed' ? 'Volver a limitarlo' : 'Reintentar' }}</FgBoton>
      </div>
    </section>
    <fieldset v-else-if="!persona && rol !== 'owner'" class="agente">
      <legend>Agente</legend>
      <template v-if="yo.tiene('agents')">
        <label class="opcion"><input v-model="propio" type="radio" name="agente" :value="true" />Uno propio, sin terminal (recomendado)</label>
        <label class="opcion"><input v-model="propio" type="radio" name="agente" :value="false" />Elegir entre los que hay</label>
      </template>
      <template v-if="propio">
        <p class="fg-meta">Fogar lo crea en OpenClaw solo para esta persona: busca en Internet y usa la casa y los aparatos, pero no ejecuta órdenes ni toca archivos.</p>
        <FgCampo v-if="pideNombre" v-model="nombreAgente" etiqueta="Nombre de su agente" pista="Letras sin acentos, cifras o guiones." />
        <label v-if="modelos.models.length > 1" class="campo">
          Modelo
          <select v-model="modelo" data-testid="modelo">
            <option v-for="m in modelos.models" :key="m" :value="m">{{ m }}</option>
          </select>
        </label>
      </template>
    </fieldset>

    <AgentesPersona
      v-if="rol !== 'owner' && !soy && toca && !persona?.own_agent && !conPropio"
      v-model:agentes="susAgentes"
      v-model:atiende="suAgente"
      :disponibles="agentes"
      :previos="antes?.allowed_agents ?? []"
      :nombrar="nombrar"
    />

    <ReglasCasa
      v-if="persona && persona.role !== 'owner' && yo.tiene('roles')"
      :yo="yo"
      :persona="persona"
      :rol="yo.rol(rolDe(persona))"
      :edita="yo.quita(persona)"
    />

    <template v-if="persona && toca">
      <FgCampo v-model="nombre" etiqueta="Nombre" />

      <section>
        <h3>Sus aparatos</h3>
        <p v-if="aparatos === null" class="fg-meta">No pude leer sus aparatos.</p>
        <ul v-else-if="aparatos.length">
          <li v-for="a in aparatos" :key="a.id">
            <span>{{ a.name }}<small v-if="a.id === session.deviceId"> · este navegador</small></span>
            <FgBoton v-if="yo.tiene('devices') && a.id !== session.deviceId" tam="sm" :disabled="ocupado" :aria-label="`Quitar ${a.name}`" @click="pide = { aparato: a }">Quitar</FgBoton>
          </li>
        </ul>
        <p v-else class="fg-meta">Todavía no ha entrado desde ninguno.</p>
      </section>

      <section>
        <h3>Cuenta</h3>
        <div class="fila">
          <template v-if="yo.quita(persona)">
            <FgBoton tam="sm" :disabled="ocupado" @click="activar(!persona.is_active)">{{ persona.is_active ? 'Desactivar' : 'Activar' }}</FgBoton>
            <FgBoton tam="sm" data-testid="baja" :ocupado="dando" :disabled="ocupado" @click="pide = {}">Dar de baja</FgBoton>
          </template>
        </div>
        <p class="fg-meta" data-testid="su-clave">
          <template v-if="soy">La tuya se cambia en «Mis dispositivos».</template>
          <template v-else>
            Su contraseña solo la elige {{ persona.display_name }}. Si la olvida, en el ordenador del gateway:
            <code>fogar-gw users reset-password {{ persona.username }}</code>
          </template>
        </p>
      </section>
    </template>

    <BarraGuardar v-if="hayCambios" :aceptar="persona ? 'Guardar' : 'Añadir'" :ocupado="ocupado" :falta="falta !== ''" @guardar="guardar" @descartar="emit('descartar')">{{ aviso }}</BarraGuardar>

    <FgConfirmar v-if="pide?.aparato" :titulo="`¿Quitar «${pide.aparato.name}»?`" aceptar="Quitar" @aceptar="confirmar" @cancelar="pide = null">
      Deja de poder entrar desde ahí hasta que inicie sesión otra vez.
    </FgConfirmar>
    <FgConfirmar v-else-if="pide" :titulo="`¿Dar de baja a ${antes?.display_name}?`" aceptar="Dar de baja" @aceptar="confirmar" @cancelar="pide = null">
      <p>Deja de poder entrar ahora mismo y se para lo que tenga en marcha.</p>
      <p>Hasta el {{ finDePlazo() }} puedes recuperarlo todo como estaba: su cuenta{{ persona?.own_agent ? ', su agente' : '' }} y sus conversaciones. Ese día se borra.</p>
      <p>Lo que recuerden de {{ antes?.display_name }} los agentes comunes no se borra.</p>
      <p v-if="hayTele">{{ MANDO }}</p>
    </FgConfirmar>
  </div>
</template>

<style scoped src="./ficha.css"></style>
