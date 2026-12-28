<script setup lang="ts">
import { computed, useId } from 'vue'
import type { HaControl, HaEntity, HaOrder } from '@/api/types'
import { accionLegible, denyLabel } from '@/lib/casa'
import FgBoton from './FgBoton.vue'

// Los controles de una entidad de Home Assistant (#464). Solo pinta lo que `GET /home/ha/controls`
// deja hacer a quien mira (`allow` o `confirm`); no decide nada ni habla con el gateway: emite
// `act` y la vista confirma, manda y avisa. El estado nuevo llega por el SSE, no de aquí.
const props = defineProps<{
  entity: HaEntity
  controls: HaControl[]
  /** Una orden de esta entidad está en vuelo. */
  ocupado?: boolean
}>()
const emit = defineEmits<{ act: [order: HaOrder] }>()
const idAssist = useId()

const permitidas = computed(() => new Set(props.controls.filter((c) => c.decision === 'allow' || c.decision === 'confirm').map((c) => c.action)))
const puede = (accion: string) => permitidas.value.has(accion)
/** Sin nada que hacer y con algo denegado: por qué (solo lectura). */
const motivo = computed(() => {
  if (permitidas.value.size) return null
  const negada = props.controls.find((c) => c.decision === 'deny')
  return negada ? denyLabel(negada.reason) : null
})

const nombre = computed(() => props.entity.name || props.entity.entity_id)
const dominio = computed(() => props.entity.domain)
const numero = (clave: string): number | null => {
  const v = props.entity.attributes[clave]
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

// Interruptor: lo que se enciende y se apaga. El resto de dominios pinta sus acciones como botones.
const CON_INTERRUPTOR = new Set(['light', 'switch', 'input_boolean', 'fan', 'climate', 'media_player'])
const APAGADO = new Set(['off', 'standby', 'unavailable', 'unknown'])
const conInterruptor = computed(() => CON_INTERRUPTOR.has(dominio.value) && (puede('turn_on') || puede('turn_off') || puede('toggle')))
const encendido = computed(() => props.entity.state !== null && !APAGADO.has(props.entity.state))
const accionInterruptor = computed(() => {
  const directa = encendido.value ? 'turn_off' : 'turn_on'
  return puede(directa) ? directa : puede('toggle') ? 'toggle' : null
})

// Deslizadores, de 0 a 100: se manda al soltar (`change`), no en cada paso.
interface Deslizador {
  clave: string
  etiqueta: string
  valor: number
  orden: (v: number) => HaOrder
}
const deslizadores = computed<Deslizador[]>(() => {
  const lista: Deslizador[] = []
  const modos = props.entity.attributes.supported_color_modes
  const regulable = Array.isArray(modos) && modos.some((m) => m !== 'onoff')
  if (dominio.value === 'light' && puede('turn_on') && regulable) {
    const brillo = numero('brightness')
    lista.push({
      clave: 'brillo',
      etiqueta: 'Brillo',
      valor: encendido.value && brillo !== null ? Math.round((brillo / 255) * 100) : 0,
      orden: (v) => ({ action: 'turn_on', params: { brightness_pct: v } }),
    })
  }
  for (const accion of ['set_cover_position', 'set_valve_position'])
    if (puede(accion))
      lista.push({ clave: accion, etiqueta: 'Posición', valor: numero('current_position') ?? 0, orden: (v) => ({ action: accion, params: { position: v } }) })
  if (puede('set_percentage'))
    lista.push({ clave: 'velocidad', etiqueta: 'Velocidad', valor: numero('percentage') ?? 0, orden: (v) => ({ action: 'set_percentage', params: { percentage: v } }) })
  if (puede('volume_set'))
    lista.push({
      clave: 'volumen',
      etiqueta: 'Volumen',
      valor: Math.round((numero('volume_level') ?? 0) * 100),
      orden: (v) => ({ action: 'volume_set', params: { volume_level: v / 100 } }),
    })
  return lista
})
function deslizar(d: Deslizador, e: Event): void {
  const input = e.target as HTMLInputElement
  const v = Math.round(Number(input.value))
  // El deslizador enseña la posición real, como el selector de modo: la nueva llega por el SSE
  // si la orden sale bien. Si se cancela la confirmación o la orden falla, no queda en un valor
  // que nunca se mandó.
  input.value = String(d.valor)
  if (Number.isFinite(v)) emit('act', d.orden(Math.min(100, Math.max(0, v))))
}

// Temperatura: «−» y «+» en pasos de `target_temp_step`, dentro del rango de la entidad (el del
// gateway cuando no lo publica: 5–35).
const temperatura = computed(() => {
  const actual = numero('temperature')
  if (!puede('set_temperature') || actual === null) return null
  const paso = numero('target_temp_step')
  return { actual, paso: paso !== null && paso > 0 ? paso : 0.5, min: numero('min_temp') ?? 5, max: numero('max_temp') ?? 35 }
})
const texto = (n: number) => String(n).replace('.', ',')
function temperaturaA(sentido: 1 | -1): number | null {
  const t = temperatura.value
  if (!t) return null
  const destino = Math.round((t.actual + sentido * t.paso) * 100) / 100
  return destino < t.min || destino > t.max ? null : destino
}
function moverTemperatura(sentido: 1 | -1): void {
  const destino = temperaturaA(sentido)
  if (destino !== null) emit('act', { action: 'set_temperature', params: { temperature: destino } })
}

const MODOS: Record<string, string> = {
  off: 'Apagado',
  heat: 'Calor',
  cool: 'Frío',
  heat_cool: 'Calor y frío',
  auto: 'Automático',
  dry: 'Secar',
  fan_only: 'Ventilar',
}
const modoLegible = (m: string) => (Object.hasOwn(MODOS, m) ? MODOS[m] : m)
const modos = computed(() => {
  const lista = props.entity.attributes.hvac_modes
  if (!puede('set_hvac_mode') || !Array.isArray(lista)) return []
  return lista.filter((m): m is string => typeof m === 'string')
})
function cambiarModo(e: Event): void {
  const select = e.target as HTMLSelectElement
  const modo = select.value
  // El selector enseña el modo real: el nuevo llega por el SSE si la orden sale bien.
  select.value = props.entity.state ?? ''
  if (modo && modo !== props.entity.state) emit('act', { action: 'set_hvac_mode', params: { hvac_mode: modo } })
}

// Lo demás, un botón por acción (escena, script, botón, cerradura, alarma, persiana, válvula…).
const CON_CONTROL_PROPIO = new Set(['toggle', 'set_cover_position', 'set_valve_position', 'set_percentage', 'set_temperature', 'set_hvac_mode', 'volume_set'])
const botones = computed<{ texto: string; orden: HaOrder }[]>(() =>
  props.controls
    .filter((c) => puede(c.action) && !CON_CONTROL_PROPIO.has(c.action))
    .filter((c) => !(conInterruptor.value && (c.action === 'turn_on' || c.action === 'turn_off')))
    .map((c) => {
      if (c.action === 'volume_mute') {
        const silenciado = props.entity.attributes.is_volume_muted === true
        return { texto: silenciado ? 'Quitar el silencio' : 'Silenciar', orden: { action: c.action, params: { is_volume_muted: !silenciado } } }
      }
      return { texto: accionLegible(dominio.value, c.action), orden: { action: c.action } }
    }),
)
</script>

<template>
  <span v-if="motivo" class="motivo fg-meta" data-testid="motivo">{{ motivo }}</span>
  <div v-else-if="permitidas.size" class="control" role="group" :aria-label="nombre" :aria-describedby="entity.exposed === false ? idAssist : undefined" :aria-busy="ocupado || undefined">
    <button
      v-if="conInterruptor"
      type="button"
      role="switch"
      class="interruptor"
      :aria-checked="encendido"
      :aria-label="nombre"
      :disabled="ocupado || !accionInterruptor"
      @click="accionInterruptor && emit('act', { action: accionInterruptor })"
    >
      <span class="pomo" aria-hidden="true" />
    </button>

    <label v-for="d in deslizadores" :key="d.clave" class="rango">
      <span class="fg-meta">{{ d.etiqueta }}</span>
      <input type="range" min="0" max="100" step="1" :value="d.valor" :disabled="ocupado" :aria-label="`${d.etiqueta} de ${nombre}`" @change="deslizar(d, $event)" />
    </label>

    <div v-if="temperatura" class="temperatura" role="group" :aria-label="`Temperatura de ${nombre}`">
      <FgBoton tam="sm" :disabled="ocupado || temperaturaA(-1) === null" aria-label="Bajar la temperatura" @click="moverTemperatura(-1)">−</FgBoton>
      <span class="grados">{{ texto(temperatura.actual) }}°</span>
      <FgBoton tam="sm" :disabled="ocupado || temperaturaA(1) === null" aria-label="Subir la temperatura" @click="moverTemperatura(1)">+</FgBoton>
    </div>

    <select v-if="modos.length" class="modo" :value="entity.state ?? ''" :disabled="ocupado" :aria-label="`Modo de ${nombre}`" @change="cambiarModo">
      <option v-if="!modos.includes(entity.state ?? '')" value="" disabled>Modo</option>
      <option v-for="m in modos" :key="m" :value="m">{{ modoLegible(m) }}</option>
    </select>

    <FgBoton v-for="b in botones" :key="b.orden.action" tam="sm" :disabled="ocupado" @click="emit('act', b.orden)">{{ b.texto }}</FgBoton>
    <!-- Lo deja el gateway (un admin), pero la integración Fogar de HA solo actúa sobre lo expuesto a Assist. -->
    <span v-if="entity.exposed === false" :id="idAssist" class="motivo fg-meta" data-testid="sin-assist">No expuesta a Assist: Home Assistant puede rechazar sus órdenes</span>
  </div>
</template>

<style scoped>
.control {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  min-width: 0;
}
.control[aria-busy='true'] {
  cursor: progress;
}
.motivo {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--velo);
  color: var(--hueso-tenue);
}
.interruptor {
  position: relative;
  flex: none;
  width: 48px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: var(--radio-pildora);
  background: var(--hilo-caido);
  cursor: pointer;
  transition: background var(--t-rapido) var(--ease-out);
}
/* El dedo necesita 44 px aunque el interruptor mida menos. */
.interruptor::before {
  content: '';
  position: absolute;
  inset: -8px 0;
}
.interruptor .pomo {
  position: absolute;
  top: 3px;
  left: 3px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--hueso-suave);
  transition: transform var(--t-rapido) var(--ease-out), background var(--t-rapido) var(--ease-out);
}
.interruptor[aria-checked='true'] {
  background: var(--accion);
}
.interruptor[aria-checked='true'] .pomo {
  transform: translateX(20px);
  background: var(--sobre-accion);
}
.interruptor:disabled {
  opacity: 0.42;
  cursor: default;
}
.rango {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 180px;
  max-width: 320px;
  min-height: 44px;
}
.rango input {
  flex: 1;
  min-width: 0;
  accent-color: var(--accion);
}
.temperatura {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.grados {
  min-width: 52px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.modo {
  height: 36px;
  padding: 0 12px;
  border-radius: var(--radio-nodo);
  border: 1px solid var(--veta);
  background: var(--noche);
  color: var(--hueso);
  font-size: 14px;
}
@media (prefers-reduced-motion: reduce) {
  .interruptor,
  .interruptor .pomo {
    transition: none;
  }
}
</style>
