<script setup lang="ts">
import { computed, nextTick, onMounted, ref, shallowRef, useTemplateRef } from 'vue'
import { createRule, deleteRule, getHouse, getReach, getRules } from '@/api/haControl'
import type { HaEntity, HaReach, HaRule, HaRuleInput, HaSnapshot, RoleRow, UserRow } from '@/api/types'
import { tipoLegible } from '@/lib/casa'
import { intentar, type Yo } from '@/lib/roles'
import FgBoton from './FgBoton.vue'
import FgConfirmar from './FgConfirmar.vue'

// Qué puede tocar de la casa una persona o, sin `persona`, quien tenga un rol. Cada regla se pone y se
// quita al momento, aparte del «Guardar» de la ficha: no toca lo que haya sin guardar en ella.
const props = defineProps<{
  yo: Yo
  persona?: UserRow
  /** El suyo, o el que se está viendo. */
  rol: RoleRow | undefined
  /** Quien mira puede cambiarlas. */
  edita: boolean
}>()

const reglas = shallowRef<HaRule[] | null>(null)
const casa = shallowRef<Omit<HaSnapshot, 'type'> | null>(null)
const alcance = shallowRef<HaReach | null>(null)
const leido = ref(false)
const fallo = ref(false)
const ocupado = ref(false)
const quien = props.persona ? { user_id: props.persona.id } : { role: props.rol!.id }
const veCasa = props.yo.tiene('house.view')

async function cargar(): Promise<void> {
  // La casa va aparte: con Home Assistant caído las reglas se ven y se quitan igual.
  const [r, c, a] = await Promise.allSettled([getRules(), ...(veCasa ? ([getHouse(), getReach(quien)] as const) : [])])
  fallo.value = r.status === 'rejected'
  if (r.status === 'fulfilled') reglas.value = r.value
  const lista = c?.status === 'fulfilled' && a?.status === 'fulfilled'
  casa.value = lista ? (c.value as Omit<HaSnapshot, 'type'>) : null
  alcance.value = lista ? (a.value as HaReach) : null
  leido.value = true
}
onMounted(cargar)

const titulo = useTemplateRef<HTMLElement>('titulo')
const selectorCual = useTemplateRef<HTMLElement>('selectorCual')
/** Lo que se acaba de pulsar se ha ido o está desactivado: el foco sigue en un sitio con sentido. */
async function recuperarFoco(destino?: () => HTMLElement | null): Promise<void> {
  await nextTick()
  const foco = document.activeElement
  if (!foco || foco === document.body || foco.matches(':disabled')) (destino?.() ?? titulo.value)?.focus({ preventScroll: true })
}
/** Hace un cambio y relee, también si lo rechazan: el aviso, la fila y el recuento cambian a la vez. */
const cambiar = (cambio: () => Promise<unknown>, hecho: string) =>
  intentar(
    ocupado,
    async () => {
      try {
        await cambio()
      } finally {
        await cargar()
      }
    },
    hecho,
  )
async function reintentar(): Promise<void> {
  ocupado.value = true
  await cargar()
  ocupado.value = false
  await recuperarFoco()
}

const suyas = computed(() => (reglas.value ?? []).filter((r) => (props.persona ? r.user_id === props.persona.id : r.role === props.rol?.id)))
const delRol = computed(() => (props.persona && props.rol ? (reglas.value ?? []).filter((r) => r.role === props.rol!.id) : []))
const controla = computed(() => Boolean(props.rol?.permissions.includes('house.control')))
const esMiembro = computed(() => !props.persona && props.rol?.id === 'member')
const gestiona = computed(() => Boolean(props.rol?.permissions.some((p) => p === 'people' || p === 'devices')))

// Lo que se puede tocar de verdad (tiene alguna acción) y no está oculto en Home Assistant.
const porId = computed(() => new Map((casa.value?.entities ?? []).filter((e) => !e.hidden).map((e) => [e.entity_id, e])))
const visibles = (ids: string[] = []) => ids.flatMap((id) => porId.value.get(id) ?? []).sort((a, b) => nombreDe(a).localeCompare(nombreDe(b), 'es'))
const puede = computed(() => visibles(alcance.value?.can))
const noPuede = computed(() => visibles(alcance.value?.cannot))
const aparatos = computed(() => [...puede.value, ...noPuede.value])
const nombreDe = (e: HaEntity) => e.name || e.entity_id
const area = (id: string | null) => casa.value?.areas.find((a) => a.area_id === id)?.name
const cuantos = (n: number) => `${n} ${n === 1 ? 'aparato' : 'aparatos'}`

function entidadDe(r: HaRule): HaEntity | undefined {
  return casa.value?.entities.find((e) => (r.registry_id && e.registry_id === r.registry_id) || e.entity_id === r.entity_id)
}
/** Sobre qué va, y una línea que lo explica. Lo que ya no está en Home Assistant se dice. */
function describir(r: HaRule): { titulo: string; detalle: string } {
  const cuenta = (pasa: (e: HaEntity) => boolean) => (casa.value ? ` · ${cuantos(aparatos.value.filter(pasa).length)}` : '')
  const ya = casa.value ? 'Ya no está en Home Assistant' : ''
  if (r.target === 'all') return { titulo: 'Toda la casa', detalle: cuenta(() => true).slice(3) }
  if (r.target === 'domain') return { titulo: tipoLegible(r.domain!), detalle: `Todos los de la casa${cuenta((e) => e.domain === r.domain)}` }
  if (r.target === 'entity') {
    const e = entidadDe(r)
    return { titulo: e ? nombreDe(e) : r.entity_id!, detalle: e ? (sinEfecto(r, e) ?? dentroDe(r, e) ?? area(e.area_id) ?? '') : ya }
  }
  if (r.target === 'device') {
    const d = casa.value?.devices.find((x) => x.id === r.device_id)
    return { titulo: d?.name || (d ? 'Un aparato sin nombre' : 'Un aparato'), detalle: d ? `Todo lo que lleva${cuenta((e) => e.device_id === r.device_id)}` : ya }
  }
  const sitio = area(r.area_id)
  const suId = `Habitación «${r.area_id}»` // sin Home Assistant no hay nombre: su id al menos la distingue
  if (r.target === 'area') return { titulo: sitio ?? suId, detalle: sitio ? `Toda la habitación${cuenta((e) => e.area_id === r.area_id)}` : ya }
  return {
    titulo: `${tipoLegible(r.domain!)} · ${sitio ?? suId}`,
    detalle: sitio ? `Solo los de esa habitación${cuenta((e) => e.area_id === r.area_id && e.domain === r.domain)}` : ya,
  }
}
/** Un permiso no da lo que el rol o los ajustes de ese aparato no dejan (un enchufe sin clasificar). */
const sinEfecto = (r: HaRule, e: HaEntity) =>
  r.effect === 'allow' && alcance.value?.cannot.includes(e.entity_id) ? 'Sigue sin poder: no lo deja su rol o el ajuste del aparato en Casa' : undefined
/** Un permiso para un aparato que está dentro de algo prohibido. */
function dentroDe(r: HaRule, e: HaEntity): string | undefined {
  if (r.effect !== 'allow') return undefined
  const encajan = [...suyas.value, ...delRol.value].filter(
    (x) =>
      x.effect === 'deny' &&
      (x.target === 'all' || (x.target === 'area' && x.area_id === e.area_id) || (x.target === 'domain' && x.domain === e.domain)),
  )
  const mayor = encajan.find((x) => x.target !== 'all') ?? encajan[0]
  return mayor && `Excepción dentro de «${describir(mayor).titulo}»`
}
const filas = computed(() => [
  ...suyas.value.map((r) => ({ r, suya: true, ...describir(r) })),
  ...delRol.value.map((r) => ({ r, suya: false, ...describir(r), detalle: `Lo dice su rol, ${props.rol!.name}${suyas.value.length ? '; si chocan, manda la suya' : ''}` })),
])

// Añadir. «Aparato» es siempre la entidad exacta: es lo único que levanta un enchufe o una escena.
const efecto = ref<HaRule['effect']>('deny')
const objetivo = ref<'area' | 'domain' | 'entity' | 'all'>('area')
const cual = ref('')
const habitaciones = computed(() =>
  (casa.value?.areas ?? []).filter((a) => aparatos.value.some((e) => e.area_id === a.area_id)).sort((a, b) => a.name.localeCompare(b.name, 'es')),
)
const opciones = computed<{ grupo: string; lista: { id: string; texto: string }[] }[]>(() => {
  if (objetivo.value === 'area') return [{ grupo: '', lista: habitaciones.value.map((a) => ({ id: a.area_id, texto: a.name })) }]
  if (objetivo.value === 'domain') {
    const tipos = [...new Set(aparatos.value.map((e) => e.domain))].map((d) => ({ id: d, texto: tipoLegible(d) }))
    return [{ grupo: '', lista: tipos.sort((a, b) => a.texto.localeCompare(b.texto, 'es')) }]
  }
  const sueltos = aparatos.value.filter((e) => !area(e.area_id))
  return [...habitaciones.value.map((a) => ({ grupo: a.name, de: aparatos.value.filter((e) => e.area_id === a.area_id) })), { grupo: 'Sin habitación', de: sueltos }]
    .filter((g) => g.de.length)
    .map(({ grupo, de }) => {
      const lista = visibles(de.map((e) => e.entity_id))
      const repetido = (e: HaEntity) => lista.filter((x) => nombreDe(x) === nombreDe(e)).length > 1
      return { grupo, lista: lista.map((e) => ({ id: e.entity_id, texto: repetido(e) ? `${nombreDe(e)} (${e.entity_id})` : nombreDe(e) })) }
    })
})
const PIDE = { area: 'Elige una habitación', domain: 'Elige un tipo', entity: 'Elige un aparato' }
const nombre = computed(() => props.persona?.display_name ?? `Quien tenga el rol «${props.rol?.name}»`)

// La primera prohibición trae más de lo que parece: se dice antes.
const pierdeEscenas = computed(() => !alcance.value?.restricted)
const pierdeHablar = computed(() => Boolean(alcance.value?.speaks) && !esMiembro.value)
const avisando = ref(false)
const anadiendo = ref(false)
function pedir(): void {
  if (efecto.value === 'deny' && (pierdeEscenas.value || pierdeHablar.value)) avisando.value = true
  else void anadir()
}
async function anadir(): Promise<void> {
  avisando.value = false
  const t = objetivo.value
  const body: HaRuleInput = { ...quien, target: t, effect: efecto.value, ...(t !== 'all' && { [t === 'domain' ? 'domain' : `${t}_id`]: cual.value }) }
  anadiendo.value = true
  if (await cambiar(() => createRule(body), 'Regla añadida')) cual.value = ''
  anadiendo.value = false
  await recuperarFoco(() => selectorCual.value)
}
async function quitar(r: HaRule): Promise<void> {
  await cambiar(() => deleteRule(r.id), 'Regla quitada')
  await recuperarFoco()
}
</script>

<template>
  <section data-testid="reglas-casa">
    <h3 ref="titulo" tabindex="-1">Qué puede tocar de la casa</h3>
    <p v-if="!leido" class="fg-meta">Leyendo las reglas…</p>
    <p v-else-if="fallo" class="fg-suave" role="alert">No pude leer las reglas de la casa. <FgBoton tam="sm" :disabled="ocupado" @click="reintentar">Reintentar</FgBoton></p>
    <template v-else>
      <p v-if="controla" class="fg-suave">Todo lo que deja {{ persona ? 'su' : 'este' }} rol, menos lo que {{ edita ? 'quites' : 'se quite' }} aquí. Vale igual desde la app o si se lo pide a un agente.</p>
      <p v-else class="fg-suave">{{ persona ? 'Su' : 'Este' }} rol no deja controlar la casa: {{ filas.length ? 'estas reglas no cambian nada ahora' : 'no hay nada que quitar' }}.</p>

      <ul v-if="filas.length">
        <li v-for="f in filas" :key="f.r.id" class="regla">
          <b :class="f.r.effect === 'allow' ? 'si' : 'no'">{{ f.r.effect === 'allow' ? 'Sí puede' : 'No puede' }}</b>
          <span>{{ f.titulo }}<small v-if="f.detalle">{{ f.detalle }}</small></span>
          <small v-if="!f.suya">En el rol</small>
          <FgBoton v-else-if="edita" tam="sm" :disabled="ocupado" :aria-label="`Quitar la regla: ${f.r.effect === 'allow' ? 'sí' : 'no'} puede, ${f.titulo}`" @click="quitar(f.r)">Quitar</FgBoton>
        </li>
      </ul>
      <p v-else-if="controla" class="fg-meta">Todavía no hay ninguna.</p>

      <p v-if="veCasa && !casa" class="fg-meta">Home Assistant no está disponible ahora{{ edita && controla ? ': puedes quitar reglas, pero no añadir' : '' }}.</p>
      <p v-else-if="!veCasa && edita && controla" class="fg-meta">Para añadir reglas hace falta poder ver la casa.</p>
      <form v-else-if="casa && edita && controla" class="nueva" :class="{ entera: objetivo === 'all' }" @submit.prevent="pedir">
        <select v-model="efecto" aria-label="Puede o no puede">
          <option value="deny">No puede</option>
          <option value="allow">Sí puede</option>
        </select>
        <select v-model="objetivo" aria-label="Qué parte de la casa" @change="cual = ''">
          <option value="area">Habitación</option>
          <option value="domain">Tipo</option>
          <option value="entity">Aparato</option>
          <option value="all">Toda la casa</option>
        </select>
        <select v-if="objetivo !== 'all'" ref="selectorCual" v-model="cual" aria-label="Cuál">
          <option value="" disabled>{{ PIDE[objetivo] }}</option>
          <template v-for="g in opciones" :key="g.grupo">
            <optgroup v-if="g.grupo" :label="g.grupo">
              <option v-for="o in g.lista" :key="o.id" :value="o.id">{{ o.texto }}</option>
            </optgroup>
            <option v-for="o in g.lista" v-else :key="o.id" :value="o.id">{{ o.texto }}</option>
          </template>
        </select>
        <FgBoton type="submit" :ocupado="anadiendo" :disabled="ocupado || (objetivo !== 'all' && !cual)">Añadir</FgBoton>
      </form>
      <p v-if="casa && edita && controla && efecto === 'allow'" class="fg-meta">«Sí puede» es la excepción a un «No puede»: no da nada que el rol no deje.</p>
    </template>
  </section>

  <section v-if="leido && !fallo && controla && (veCasa || filas.length)" data-testid="con-reglas">
    <h3>Con estas reglas</h3>
    <template v-if="alcance">
      <details v-if="noPuede.length">
        <summary>Puede tocar {{ cuantos(puede.length) }} y {{ noPuede.length }} no. <span class="cuales">Ver cuáles</span></summary>
        <p class="fg-meta">No puede tocar:</p>
        <ul class="lista-no">
          <li v-for="e in noPuede" :key="e.entity_id"><span>{{ nombreDe(e) }}</span><small>{{ area(e.area_id) }}</small></li>
        </ul>
      </details>
      <p v-else>Puede tocar {{ cuantos(puede.length) }}: todos.</p>
      <p v-if="alcance.restricted" class="fg-meta">Tampoco puede usar escenas, grupos, enchufes ni interruptores: Fogar no sabe qué mueven.<template v-if="edita"> Puedes permitir uno en concreto si su rol lo deja o si está marcado «Cotidiana» en Casa.</template></p>
      <p v-if="!alcance.speaks" class="fg-meta">En las conversaciones de la casa puede leer, pero no escribir. En las suyas, todo igual.</p>
      <p v-if="alcance.restricted && gestiona" class="fg-meta">Tampoco puede cambiar a las personas que controlan la casa, ni sus aparatos.</p>
    </template>
    <p v-else-if="veCasa" class="fg-suave">Ahora no puedo contar qué puede tocar. <FgBoton tam="sm" :disabled="ocupado" @click="reintentar">Reintentar</FgBoton></p>
    <p v-if="esMiembro && filas.length" class="fg-meta">Valen también para lo que se pida desde la tele o los altavoces compartidos y en las conversaciones de la casa.</p>
    <p v-if="filas.length" class="fg-meta">No cubren lo que un agente haga con Fogar TV. Un agente con terminal en el servidor podría saltárselas.</p>
  </section>

  <FgConfirmar v-if="avisando" titulo="Esta prohibición quita algo más" aceptar="Añadir" @aceptar="anadir" @cancelar="avisando = false">
    <template v-if="pierdeEscenas">{{ nombre }} tampoco podrá usar escenas, grupos, enchufes ni interruptores. </template>
    <template v-if="pierdeHablar">En las conversaciones de la casa podrá leer, pero no escribir. </template>
    <template v-if="pierdeEscenas && gestiona">Tampoco podrá cambiar a las personas que controlan la casa, ni sus aparatos. </template>
    <template v-if="esMiembro">Vale también para lo que se pida desde la tele o los altavoces compartidos y en las conversaciones de la casa.</template>
  </FgConfirmar>
</template>

<style scoped src="./ficha.css"></style>
<style scoped>
section {
  container-type: inline-size;
}
h3 {
  outline: none;
}
.regla {
  min-height: 56px;
  padding: 8px 0;
}
.regla > span {
  flex: 1;
}
.regla > span small {
  display: block;
}
.regla b {
  flex: none;
  width: 72px;
  font-size: 14px;
  font-weight: 600;
}
.no {
  color: var(--error);
}
.si {
  color: var(--correcto);
}
.nueva {
  display: grid;
  grid-template-columns: 116px 132px minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
}
.nueva.entera {
  grid-template-columns: 116px 150px auto;
  justify-content: start;
}
.nueva > :last-child {
  min-width: 108px; /* con el giro dentro no crece */
}
summary {
  cursor: pointer;
  list-style: none;
}
summary::-webkit-details-marker {
  display: none;
}
.cuales {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.lista-no {
  margin-top: 8px;
}
.lista-no li {
  min-height: 40px;
}
/* El ancho de la ficha, no el de la ventana: con la lista al lado es estrecha también en un portátil. */
@container (max-width: 500px) {
  section button {
    min-height: 44px;
  }
  summary {
    padding: 11px 0;
  }
  .nueva,
  .nueva.entera {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  }
  .nueva > :nth-child(3),
  .nueva > :nth-child(4) {
    grid-column: 1 / -1;
  }
}
</style>
