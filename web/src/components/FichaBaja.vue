<script setup lang="ts">
import { computed, ref, useTemplateRef } from 'vue'
import { recoverAgent, recoverUser, retryManagedAgent } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { AgentRow, UserRow } from '@/api/types'
import { estadoBaja } from '@/lib/agentePropio'
import { nombreDe } from '@/lib/agentes'
import { diaDe, seBorra, vencido } from '@/lib/baja'
import { recuperarFoco } from '@/lib/foco'
import { intentar, type Yo } from '@/lib/roles'
import FgBoton from './FgBoton.vue'
import FgEstado from './FgEstado.vue'

// Lo que se puede recuperar: una persona de baja (con `persona`, `agente` no va) o un agente eliminado.
const props = defineProps<{
  yo: Yo
  persona?: UserRow
  agente?: AgentRow
  /** De quién es el agente; `undefined` si es común. */
  duena?: UserRow
  nombrar?: (id: string) => string
}>()
const sucio = defineModel<boolean>('sucio', { required: true })
const emit = defineEmits<{ guardado: [id: string]; cambiado: [] }>()
sucio.value = false // si otro la quitó con la ficha abierta, lo que hubiera sin guardar ya no se puede guardar

const raiz = useTemplateRef<HTMLElement>('raiz')
const ocupado = ref(false)
const reintentando = ref(false)
const quien = computed(() => (props.persona ?? props.agente)!)
const nombre = computed(() => (props.persona ? props.persona.display_name : nombreDe(props.agente!)))
const suAgente = computed(() => props.persona?.own_agent ?? props.agente)
const motivo = computed(() => suAgente.value?.reason)
const pendiente = computed(() => suAgente.value && estadoBaja(suAgente.value))
const otroEnSuSitio = computed(() => motivo.value === 'workspace_changed')
const loSuyo = computed(() => {
  if (motivo.value === 'name_taken') return 'Fogar no llegó a crearlo'
  if (motivo.value === 'erasing') return 'Borrándose…'
  if (otroEnSuSitio.value) return ''
  return `${motivo.value === 'removed' ? 'Quitado de OpenClaw. ' : ''}Conserva su memoria y su carpeta`
})
// Quitarlo termina solo, con la ficha abierta: se guarda el hueco de lo que decía para que nada se mueva.
const alAbrir = pendiente.value
const suyoAlAbrir = loSuyo.value
const conPersona = computed(() => props.agente?.with_person)
const mio = computed(() => props.agente?.kind === 'own' && props.agente.user_id === props.yo.id)
const puedo = computed(() => {
  if (props.persona) return props.yo.quita(props.persona)
  if (props.agente!.kind === 'common') return props.yo.agentes === null
  return !mio.value && Boolean(props.duena && props.yo.toca(props.duena))
})
// Fallaría seguro: lo que hay que hacer antes.
const antesHay = computed(() => {
  const d = props.duena
  if (d?.purge_at) return `${d.display_name} está de baja. Para recuperar este agente, recupera antes a ${d.display_name} en Personas.`
  return d?.own_agent ? `${d.display_name} ya tiene otro agente propio. Para recuperar este, elimina antes el otro.` : ''
})
const vuelve = computed(() => {
  const sesion = props.persona ? ' Tendrá que iniciar sesión otra vez en sus aparatos.' : ''
  if (otroEnSuSitio.value)
    return `${props.persona ? 'Vuelve con su cuenta y sus conversaciones. Su agente no' : 'No'} volverá a contestar hasta que quites el otro en OpenClaw.${sesion}`
  return `Vuelve con lo mismo que tenía.${sesion}${props.agente?.kind === 'common' ? ' Quien ahora habla con otro seguirá con ese.' : ''}`
})
const n = computed(() => props.persona?.private_conversations ?? 0)

async function recuperar(): Promise<void> {
  const { id } = quien.value
  const mandar = async () => {
    if (props.persona) return void (await recoverUser(id))
    try {
      await recoverAgent(id)
    } catch (e) {
      // El mismo código que al dar agentes, pero aquí lo que estorba se le dio mientras tanto.
      if (e instanceof ApiError && e.message === 'own_agent_only') throw new ApiError('invalid', 422, 'own_agent_only_now')
      throw e
    }
  }
  if (await intentar(ocupado, mandar, props.persona ? `${nombre.value} ha vuelto` : `«${nombre.value}» ha vuelto`)) {
    ocupado.value = true // hasta que la vista relea y vuelva a montar la ficha
    emit('guardado', id)
  } else await recuperarFoco(null, () => raiz.value?.querySelector('.recuperar button'))
}
async function reintentar(): Promise<void> {
  reintentando.value = true
  const bien = await intentar(ocupado, () => retryManagedAgent(suAgente.value!.id), 'En ello')
  reintentando.value = false
  if (bien) emit('cambiado')
  await recuperarFoco(null, () => raiz.value?.querySelector(bien ? 'h2' : '.reintentar'))
}
</script>

<template>
  <div ref="raiz" class="ficha">
    <div>
      <h2 class="nombre" tabindex="-1">{{ nombre }}</h2>
      <p class="fg-meta">
        {{ persona ? 'De baja' : 'Eliminado' }}{{ quien.left_at ? ` ${persona ? 'desde el' : 'el'} ${diaDe(quien.left_at)}` : '' }} · {{ seBorra(quien.purge_at!) }}{{ agente?.kind === 'own' && duena ? ` · Era de ${duena.display_name}` : '' }}
      </p>
    </div>

    <section v-if="persona">
      <h3>Qué se guarda</h3>
      <ul>
        <li><span>Su cuenta<small>{{ nombre }} ya no puede entrar</small></span></li>
        <li v-if="persona.own_agent">
          <span>Su agente, «{{ nombrar?.(persona.own_agent.id) ?? persona.own_agent.id }}»
            <small class="situacion">
              <span data-zona="estado" aria-live="polite"><FgEstado v-if="pendiente" v-bind="pendiente" />{{ pendiente && loSuyo ? ' ' : '' }}{{ loSuyo }}</span>
              <span v-if="alAbrir" class="hueco" aria-hidden="true"><FgEstado v-bind="alAbrir" /> {{ suyoAlAbrir }}</span>
            </small>
          </span>
          <FgBoton v-if="otroEnSuSitio && puedo && yo.tiene('agents')" class="reintentar" tam="sm" :ocupado="reintentando" :disabled="ocupado" @click="reintentar">Reintentar</FgBoton>
        </li>
        <li v-if="n">
          <span>{{ n === 1 ? '1 conversación privada' : `${n} conversaciones privadas` }}<small>No se {{ n === 1 ? 'puede' : 'pueden' }} leer desde Fogar</small></span>
        </li>
      </ul>
    </section>

    <p v-if="conPersona">Se fue con {{ duena?.display_name ?? 'su persona' }} y vuelve a la vez: se recupera en Personas.</p>
    <p v-else-if="antesHay">{{ antesHay }}</p>
    <section v-else-if="!vencido(quien.purge_at!) && motivo !== 'erasing'">
      <template v-if="puedo">
        <div class="fila recuperar">
          <FgBoton variante="principal" :ocupado="ocupado && !reintentando" :disabled="ocupado" @click="recuperar">{{ persona ? `Recuperar a ${nombre}` : 'Recuperar' }}</FgBoton>
        </div>
        <p class="fg-meta">{{ vuelve }}</p>
      </template>
      <p v-else class="fg-meta">
        No {{ persona ? 'la' : 'lo' }} puedes recuperar tú: {{ mio ? 'tu propio agente lo recupera otra persona.' : agente?.kind === 'common' ? 'hace falta poder usar todos los agentes.' : `${persona ? '' : 'su persona '}puede más que tú.` }}
      </p>
    </section>

    <p v-if="suAgente && !otroEnSuSitio && motivo !== 'name_taken'" class="fg-meta">Al borrarse, los archivos de{{ persona ? ' su agente' : 'l agente' }} pasan a la papelera del servidor. Fogar no la vacía.</p>

    <!-- Al final: cambia solo, y así no mueve nada. -->
    <div v-if="agente" class="fila">
      <p data-zona="estado" aria-live="polite"><FgEstado v-if="pendiente" v-bind="pendiente" /><span v-else-if="motivo === 'removed'" class="fg-meta">Quitado de OpenClaw.</span></p>
      <FgBoton v-if="otroEnSuSitio && puedo" class="reintentar" tam="sm" :ocupado="reintentando" :disabled="ocupado" @click="reintentar">Reintentar</FgBoton>
    </div>
  </div>
</template>

<style scoped src="./ficha.css"></style>
<style scoped>
li {
  padding: 9px 0;
}
li small {
  display: block;
}
.situacion {
  display: grid;
}
.situacion > * {
  grid-area: 1 / 1;
}
.hueco {
  visibility: hidden;
}
.reintentar {
  flex: none;
}
.recuperar :deep(.boton) {
  padding: 10px 20px;
  height: auto;
  min-height: 44px;
  white-space: normal; /* un nombre muy largo no se sale en el móvil */
}
</style>
