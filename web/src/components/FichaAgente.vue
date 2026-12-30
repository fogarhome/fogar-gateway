<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { createAgent, createOwnAgent, deleteAgent, listUsers, retryManagedAgent, updateAgent, updateUser } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { AgentModels, AgentRow, ToolGroup, UserRow } from '@/api/types'
import { estadoPropio } from '@/lib/agentePropio'
import { ID_VALIDO, idDesde, nombrador, nombreDe, USOS, usan } from '@/lib/agentes'
import { finDePlazo, porQueSeQueda } from '@/lib/baja'
import { dondeEjecuta } from '@/lib/ejecucion'
import { recuperarFoco } from '@/lib/foco'
import { enumerar, intentar, type Yo } from '@/lib/roles'
import BarraGuardar from './BarraGuardar.vue'
import FgBoton from './FgBoton.vue'
import FgCampo from './FgCampo.vue'
import FgConfirmar from './FgConfirmar.vue'
import FgEstado from './FgEstado.vue'

// Un agente (sin `agente`, crear uno). Nombre, modelo y usos esperan a «Guardar»; quién lo usa, al momento.
const props = defineProps<{ yo: Yo; agente?: AgentRow; agentes: AgentRow[]; gente: UserRow[]; modelos: AgentModels }>()
const sucio = defineModel<boolean>('sucio', { required: true })
const emit = defineEmits<{ guardado: [id: string]; cambiado: []; descartar: [] }>()

// Como estaba al abrir: se manda solo lo que cambió quien mira.
const antes = props.agente
const TODOS = USOS.map((u) => u.id)
const gestionado = !antes || (antes.kind !== 'unmanaged' && (antes.kind === 'common' || antes.user_id !== null))
const comun = ref(antes?.kind === 'common')
const nombre = ref(antes ? nombreDe(antes) : '')
const modelo = ref<string | null>(antes?.model ?? null)
const usos = ref<ToolGroup[]>([...(antes?.tools ?? TODOS)])
const ocupado = ref(false)
const raiz = useTemplateRef<HTMLElement>('raiz')
const titulo = () => raiz.value?.querySelector('h2')

const suyo = antes?.kind === 'own' && antes.user_id === props.yo.id
const duena = computed(() => props.gente.find((u) => u.id === props.agente?.user_id))
const puedoCambiar = computed(() => {
  if (!antes || suyo) return true
  if (antes.kind === 'common') return props.yo.agentes === null || props.yo.agentes.includes(antes.id)
  return Boolean(duena.value && props.yo.toca(duena.value))
})
const lista = computed(() => !props.agente || props.agente.state === 'ready')
const opciones = computed(() => [...new Set([...(antes?.model ? [antes.model] : []), ...props.modelos.models])])
const deQuien = computed(() => (antes?.kind === 'common' ? 'Común' : suyo ? 'Es el tuyo' : `De ${duena.value?.display_name ?? 'una persona'}`))

// Crear.
const candidatas = computed(() => props.gente.filter((u) => u.role !== 'owner' && !u.own_agent && u.id !== props.yo.id && props.yo.toca(u)))
const creaComunes = props.yo.agentes === null
if (!antes && creaComunes && !candidatas.value.length) comun.value = true
const persona = ref('')
const para = computed(() => candidatas.value.find((u) => u.id === persona.value))
watch(para, (p, vieja) => {
  if (p && (!nombre.value || nombre.value === vieja?.display_name)) nombre.value = p.display_name
})
const pierde = computed(() => {
  const p = para.value
  if (!p) return ''
  if (p.allowed_agents === null) return `${p.display_name} podía usarlos todos: se queda con el suyo y los comunes. Sus conversaciones con los demás se quedan para leer, pero no podrá seguirlas.`
  const comunes = props.agentes.filter((a) => a.kind === 'common').map((a) => a.id)
  const deja = p.allowed_agents.filter((a) => !comunes.includes(a))
  if (!deja.length) return ''
  return `${p.display_name} dejará de usar ${enumerar(deja.map((a) => `«${nombrador(props.agentes)(a)}»`))}. Sus conversaciones con ${deja.length > 1 ? 'ellos' : 'él'} se quedan para leer, pero no podrá seguirlas.`
})
const cogido = ref<string | null>(null) // el que OpenClaw ya tiene
const idElegido = ref('')
const pideId = computed(() => !antes && (cogido.value !== null || (comun.value && nombre.value.trim() !== '' && !idDesde(nombre.value))))

const errorId = computed(() =>
  cogido.value !== null && ['', cogido.value].includes(idElegido.value.trim()) ? 'Ese nombre ya está cogido en OpenClaw. Pon otro aquí; el de arriba no cambia.' : null,
)

const cambio = computed(() => {
  const c: { name?: string; model?: string; tools?: ToolGroup[] } = {}
  if (nombre.value.trim() !== (antes ? nombreDe(antes) : '')) c.name = nombre.value.trim()
  if (modelo.value && modelo.value !== antes?.model) c.model = modelo.value
  if (!antes || TODOS.some((u) => usos.value.includes(u) !== antes.tools?.includes(u))) c.tools = usos.value
  return c
})
const hayCambios = computed(() => !antes || (gestionado && Object.keys(cambio.value).length > 0))
watch(() => (antes ? hayCambios.value : Boolean(nombre.value || persona.value)), (si) => (sucio.value = si), { immediate: true })
const barra = computed(() => hayCambios.value && lista.value && puedoCambiar.value)
const falta = computed(() =>
  enumerar(
    [
      !antes && !comun.value && !para.value && 'elegir a una persona',
      !nombre.value.trim() && 'el nombre',
      pideId.value && !ID_VALIDO.test(idElegido.value.trim()) && 'otro nombre en OpenClaw',
      !usos.value.length && 'dejarle usar al menos una cosa',
    ].filter((x): x is string => typeof x === 'string'),
  ),
)
const aviso = computed(() => {
  if (falta.value) return `Falta ${falta.value}.`
  if (!antes) return comun.value ? 'Podrán usarlo quienes pueden usar todos y los aparatos de la casa.' : `Solo ${para.value?.display_name} hablará con él.`
  if (!cambio.value.tools) return 'Cambios sin guardar.'
  return `Al cambiar lo que puede usar, deja de contestar unos segundos mientras Fogar lo comprueba.${antes.kind === 'own' ? ` En ese rato, ${suyo ? 'tú' : duena.value?.display_name} tampoco puede hablar con otros.` : ''}`
})
function alternar(u: ToolGroup, si: boolean): void {
  usos.value = TODOS.filter((x) => (x === u ? si : usos.value.includes(x)))
}

async function guardar(): Promise<void> {
  if (falta.value) return
  let id = antes?.id ?? ''
  let esCogido = false
  const pulsado = document.activeElement
  const mandar = async () => {
    if (antes) return void (await updateAgent(antes.id, cambio.value))
    const otro = pideId.value ? idElegido.value.trim() : ''
    try {
      if (comun.value) id = (await createAgent({ id: otro || idDesde(nombre.value), name: nombre.value.trim(), ...cambio.value })).id
      else id = (await createOwnAgent(persona.value, { ...(otro && { id: otro }), ...cambio.value })).own_agent!.id
    } catch (e) {
      if (e instanceof ApiError && e.message === 'agent_name_taken') {
        cogido.value = otro
        esCogido = true
      }
      throw e
    }
  }
  if (await intentar(ocupado, mandar, antes ? 'Guardado' : `Preparo a «${nombre.value.trim()}»`)) {
    ocupado.value = true // hasta que la vista relea y vuelva a montar la ficha
    emit('guardado', id)
  } else if (esCogido) {
    await nextTick()
    raiz.value?.querySelector<HTMLElement>('.en-openclaw input')?.focus()
  } else await recuperarFoco(pulsado, () => pulsado)
}
async function reintentar(): Promise<void> {
  const pulsado = document.activeElement
  const bien = await intentar(ocupado, () => retryManagedAgent(antes!.id), 'En ello')
  if (bien) emit('cambiado')
  await recuperarFoco(pulsado, bien ? titulo : () => pulsado)
}

// Quién lo usa.
const quien = computed(() => (props.agente ? usan(props.agente, props.gente) : []))
// Los eliminados siguen en las listas por si vuelven, pero no cuentan como otro con el que hablar.
const quedarian = (ids: string[]) => ids.filter((id) => !props.agentes.some((a) => a.id === id && a.purge_at))
const editable = (u: UserRow) => u.allowed_agents !== null && u.id !== props.yo.id && props.yo.toca(u)
const otros = computed(() => (props.agente?.kind === 'common' && puedoCambiar.value ? props.gente.filter((u) => editable(u) && !quien.value.includes(u)) : []))
async function poner(u: UserRow, si: boolean): Promise<void> {
  const id = antes!.id
  const mandar = async () => {
    // Con lo que tiene ahora, no con lo que se leyó al entrar.
    const hoy = (await listUsers()).find((x) => x.id === u.id)
    if (!hoy?.allowed_agents) throw new ApiError('conflict', 409, 'user_changed')
    const quedan = si ? [...new Set([...hoy.allowed_agents, id])] : hoy.allowed_agents.filter((a) => a !== id)
    const vivos = quedarian(quedan)
    if (!vivos.length) throw new ApiError('conflict', 409, 'user_changed')
    await updateUser(u.id, { allowed_agents: quedan, agent: hoy.agent && vivos.includes(hoy.agent) ? hoy.agent : vivos[0]! })
  }
  const pulsado = document.activeElement
  await intentar(ocupado, mandar, si ? `${u.display_name} ya puede usarlo` : `${u.display_name} ya no lo usa`)
  emit('cambiado')
  nueva.value = ''
  await recuperarFoco(pulsado, () => raiz.value?.querySelector('.quien'))
}
const nueva = ref('')
function anadir(): void {
  const u = otros.value.find((x) => x.id === nueva.value)
  if (u) void poner(u, true)
}

// Eliminarlo: uno común quita chats de otros, así que pide poder usarlos todos; el de uno mismo, otra persona.
const puedoEliminar = computed(() => gestionado && !suyo && (antes?.kind === 'common' ? props.yo.agentes === null : puedoCambiar.value))
const usuarios = computed(() => quien.value.filter((u) => u.is_active).length)
const pide = ref(false)
const eliminando = ref(false)
async function eliminar(): Promise<void> {
  pide.value = false
  const a = antes!
  const h2 = titulo() ?? null
  eliminando.value = true
  void recuperarFoco(null, () => h2) // el botón se apaga mientras tanto
  if (await intentar(ocupado, () => deleteAgent(a.id), `«${nombreDe(a)}» eliminado`)) {
    ocupado.value = true // hasta que la vista relea y enseñe cómo recuperarlo
    return emit('guardado', a.id)
  }
  eliminando.value = false
  await recuperarFoco(h2, () => raiz.value?.querySelector('.eliminar button'))
}
</script>

<template>
  <div ref="raiz" class="ficha">
    <div>
      <h2 class="nombre" tabindex="-1">{{ agente ? nombreDe(agente) : 'Crear un agente' }}</h2>
      <p v-if="!agente" class="fg-meta">Nace sin terminal ni acceso a los archivos del servidor.</p>
      <p v-else-if="!gestionado" class="fg-meta">
        «{{ agente.id }}» en OpenClaw<template v-if="agente.default"> · Por defecto</template><template v-if="agente.model"> · {{ agente.model }}</template>
      </p>
      <p v-else class="fg-meta">
        {{ deQuien }} · {{ lista ? 'Listo · Sin terminal ni archivos del servidor' : agente.reason ? 'Parado' : 'Preparando…' }}
      </p>
      <template v-if="agente && gestionado">
        <div data-zona="estado" aria-live="polite">
          <p v-if="!lista" class="situacion"><FgEstado v-bind="estadoPropio(agente)" /></p>
          <span v-else class="fg-solo-lector">Listo</span>
        </div>
        <div v-if="agente.reason && puedoCambiar" class="reintentar">
          <FgBoton tam="sm" :ocupado="ocupado" @click="reintentar">{{ agente.reason === 'agent_changed' ? 'Volver a limitarlo' : 'Reintentar' }}</FgBoton>
        </div>
      </template>
    </div>

    <template v-if="gestionado">
      <fieldset class="formulario" :disabled="!lista || !puedoCambiar || ocupado">
        <section v-if="!agente" role="radiogroup" aria-labelledby="para-quien">
          <h3 id="para-quien">¿Para quién?</h3>
          <label class="radio" :class="{ apagado: !candidatas.length }">
            <input v-model="comun" type="radio" name="para" :value="false" :disabled="!candidatas.length" />
            <span>Para una persona<small>{{ candidatas.length ? 'Nadie más habla con él y su memoria va aparte.' : 'No hay nadie a quien le puedas crear uno: o ya lo tiene, o es dueño.' }}</small></span>
          </label>
          <label class="radio" :class="{ apagado: !creaComunes }">
            <input v-model="comun" type="radio" name="para" :value="true" :disabled="!creaComunes" />
            <span>Común<small>{{ creaComunes ? 'Lo usan quienes tú digas y quienes puedan usar todos. Comparten su memoria.' : 'Solo los crea quien puede usar todos los agentes.' }}</small></span>
          </label>
          <label v-if="!comun && candidatas.length" class="campo">
            Persona
            <select v-model="persona" data-testid="persona">
              <option value="">Elige a una persona</option>
              <option v-for="u in candidatas" :key="u.id" :value="u.id">{{ u.display_name }}</option>
            </select>
          </label>
          <p class="fg-suave pierde" data-zona="pierde" aria-live="polite">{{ comun ? '' : pierde }}</p>
        </section>

        <div class="campos">
          <FgCampo v-model="nombre" etiqueta="Nombre" autocomplete="off" :disabled="!lista || !puedoCambiar" />
          <label class="campo">
            Modelo
            <select v-model="modelo" data-testid="modelo">
              <option v-if="!agente || !agente.model" :value="null">El de siempre{{ modelos.default ? ` (${modelos.default})` : '' }}</option>
              <option v-for="m in opciones" :key="m" :value="m">{{ m }}</option>
            </select>
          </label>
          <FgCampo v-if="pideId" v-model="idElegido" class="en-openclaw" etiqueta="Nombre en OpenClaw" autocomplete="off" :error="errorId" pista="Letras sin acentos, cifras o guiones." />
        </div>

        <section>
          <h3>Qué puede usar</h3>
          <p v-if="suyo" class="fg-meta">Lo que puede usar tu propio agente lo cambia otra persona.</p>
          <div>
            <label v-for="u in USOS" :key="u.id" class="permiso" :class="{ fijo: suyo || !lista || !puedoCambiar }">
              <span>{{ u.texto }}<small v-if="u.pista">{{ u.pista }}</small></span>
              <input
                type="checkbox"
                role="switch"
                :data-uso="u.id"
                :checked="usos.includes(u.id)"
                :disabled="suyo"
                @change="alternar(u.id, ($event.target as HTMLInputElement).checked)"
              />
            </label>
          </div>
        </section>
      </fieldset>
      <p v-if="!puedoCambiar" class="fg-meta">No lo puedes cambiar tú: {{ agente?.kind === 'common' ? 'no está entre tus agentes.' : 'su persona puede más que tú.' }}</p>
    </template>
    <template v-else-if="agente">
      <p v-if="agente.kind === 'own'">Su persona ya no está en este Fogar. El agente y su memoria siguen en OpenClaw: solo se puede cambiar o borrar allí.</p>
      <p v-else>Este agente no lo creó Fogar, así que se cambia en OpenClaw.</p>
      <section>
        <h3>Dónde ejecuta</h3>
        <p>{{ dondeEjecuta({ agent: agente.id, terminal: agente.terminal, files: agente.files }) }}</p>
      </section>
    </template>

    <section v-if="agente && !(agente.kind === 'own' && gestionado)">
      <h3 class="quien" tabindex="-1">Quién lo usa</h3>
      <ul>
        <li v-for="u in quien" :key="u.id">
          <span>{{ u.display_name }}<small v-if="!u.is_active"> · cuenta desactivada</small><small v-else-if="u.allowed_agents === null"> · puede usar todos</small><small v-else-if="agente.kind === 'common' && quedarian(u.allowed_agents).length === 1"> · es el único que tiene</small></span>
          <template v-if="agente.kind === 'common' && puedoCambiar && editable(u)">
            <FgBoton v-if="quedarian(u.allowed_agents!).length > 1" tam="sm" :disabled="ocupado" :aria-label="`Quitar a ${u.display_name}`" @click="poner(u, false)">Quitar</FgBoton>
            <RouterLink v-else to="/personas" class="enlace">Darle otro en Personas</RouterLink>
          </template>
        </li>
        <li v-if="agente.kind === 'common' || agente.household"><span>Los aparatos de la casa</span></li>
        <li v-else-if="!quien.length"><span class="fg-meta">Nadie ahora mismo.</span></li>
      </ul>
      <div v-if="otros.length" class="anadir">
        <label class="campo">
          Añadir a alguien
          <select v-model="nueva" data-testid="anadir" :disabled="ocupado">
            <option value="">Elige a una persona</option>
            <option v-for="u in otros" :key="u.id" :value="u.id">{{ u.display_name }}</option>
          </select>
        </label>
        <FgBoton :disabled="ocupado || !nueva" @click="anadir">Añadir</FgBoton>
      </div>
      <p v-if="agente.kind === 'common'" class="fg-suave">Comparten la memoria del agente: puede contarle a uno algo que le dijo otro.</p>
      <p v-else-if="agente.kind === 'unmanaged'" class="fg-meta">Quién lo usa se cambia en la ficha de cada persona.</p>
    </section>

    <section v-if="agente && puedoEliminar" class="eliminar">
      <h3>Eliminar</h3>
      <div class="fila">
        <FgBoton tam="sm" :ocupado="eliminando" :disabled="ocupado || Boolean(agente.stays)" :aria-describedby="agente.stays ? 'se-queda' : undefined" @click="pide = true">Eliminar agente</FgBoton>
      </div>
      <p v-if="agente.stays" id="se-queda" class="fg-meta">{{ porQueSeQueda(agente.stays, agente.kind) }}</p>
    </section>

    <!-- La barra aparece y desaparece: lo que dice se lee desde aquí, que siempre está. -->
    <p class="fg-solo-lector" data-zona="guardar" role="status">{{ barra ? aviso : '' }}</p>
    <BarraGuardar v-if="barra" :aceptar="agente ? 'Guardar' : 'Crear'" :ocupado="ocupado" :falta="falta !== ''" @guardar="guardar" @descartar="emit('descartar')"><span aria-hidden="true">{{ aviso }}</span></BarraGuardar>

    <FgConfirmar v-if="pide && agente" :titulo="`¿Eliminar «${nombreDe(agente)}»?`" aceptar="Eliminar" @aceptar="eliminar" @cancelar="pide = false">
      <template v-if="agente.kind === 'common'">
        <p>Deja de contestar ahora mismo. Lo usan {{ usuarios ? `${usuarios === 1 ? 'una persona' : `${usuarios} personas`} y ` : '' }}los aparatos de la casa.</p>
        <p>Las conversaciones con él, también las privadas de cada uno, no se podrán abrir.</p>
      </template>
      <template v-else>
        <p>Deja de contestar ahora mismo. {{ duena?.display_name }} sigue en Fogar y puede hablar con los otros agentes que tiene.</p>
        <p>Sus conversaciones con él no se podrán abrir.</p>
      </template>
      <p>Hasta el {{ finDePlazo() }} puedes recuperarlo todo. Ese día se borra.</p>
    </FgConfirmar>
  </div>
</template>

<style scoped src="./ficha.css"></style>
<style scoped>
.formulario {
  display: flex;
  flex-direction: column;
  gap: 32px;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.situacion {
  margin-top: 20px;
}
.reintentar {
  margin-top: 12px;
}
.quien {
  outline: none;
}
/* Vacío sigue en el árbol de accesibilidad, pero no abre hueco. */
.pierde:empty {
  position: absolute;
}
select {
  transition: opacity var(--t-rapido) ease;
}
.campos :deep(input) {
  transition:
    border-color var(--t-rapido) ease,
    opacity var(--t-rapido) ease;
}
.campos {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
  gap: 16px;
}
.campos .campo {
  max-width: none;
}
.radio {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--veta);
  border-radius: var(--radio-nodo);
  cursor: pointer;
}
.radio:has(input:checked) {
  border-color: var(--hueso);
}
.radio.apagado {
  cursor: default;
  color: var(--hueso-tenue);
}
.radio small {
  display: block;
}
.radio input {
  flex: none;
  width: 18px;
  height: 18px;
  margin: 2px 0 0;
  accent-color: var(--hueso);
}
.anadir {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
}
.anadir .campo {
  flex: 1 1 220px;
}
select:disabled,
.campos :deep(input:disabled) {
  opacity: 0.6;
}
.enlace {
  flex: none;
  font-size: 14px;
  text-decoration: underline;
  text-underline-offset: 3px;
}
</style>
