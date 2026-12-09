<script setup lang="ts">
// The tool stack above a Fogar reply (docs/ui/tool-stack.md): one quiet line (what runs, or what it
// did and how long it took) that unfolds into the list of steps. The same component live, finished and
// reopened from history: everything it shows comes from `lib/toolStack.ts`. It never moves the reply.
import { computed, h, nextTick, onBeforeUnmount, reactive, ref, useId, useTemplateRef, watch, type FunctionalComponent } from 'vue'
import { lineView, moreLabel, rowState, rowView, visibleRows, type RowIcon, type StackMode, type StackRow } from '@/lib/toolStack'
import FgBoton from './FgBoton.vue'
import FgIcono from './FgIcono.vue'

const props = defineProps<{
  rows: StackRow[]
  modo: StackMode
  /** Client clock (ms) at `turn_start` and `turn_end`; absent in history. */
  startedAt?: number | null
  endedAt?: number | null
}>()

const id = useId()
const abierta = ref(false)
const todas = ref(false)
const vacia = computed(() => props.rows.length === 0)
const raiz = useTemplateRef<HTMLElement>('raiz')

// The live clock: ticks on each whole second of the turn, only while it is open.
const now = ref(Date.now())
let reloj: ReturnType<typeof setTimeout> | undefined
function tic(): void {
  now.value = Date.now()
  reloj = setTimeout(tic, 1000 - ((now.value - (props.startedAt ?? now.value)) % 1000) + 5)
}
watch(
  () => props.modo === 'live',
  (vivo) => {
    clearTimeout(reloj)
    if (vivo) tic()
  },
  { immediate: true },
)
onBeforeUnmount(() => clearTimeout(reloj))

const linea = computed(() => lineView(props.rows, props.modo, props.startedAt ?? null, props.endedAt ?? null, now.value))
const corte = computed(() => visibleRows(props.rows))
const mas = computed(() => moreLabel(corte.value.hidden))
const filas = computed(() =>
  (todas.value ? props.rows : corte.value.visible).map((row) => ({ row, view: rowView(row, props.modo, now.value) })),
)

// Motion only for what changes here: a step that arrives grows in, a step that changes state fades its
// icon and word. Rows already there when it mounts (history, joining mid-turn) never move.
const llegan = reactive(new Set<string>())
const cambian = reactive(new Set<string>())
const vistos = new Map(props.rows.map((r) => [r.key, rowState(r, props.modo)]))
function marcar(set: Set<string>, key: string): void {
  set.add(key)
  setTimeout(() => set.delete(key), 400)
}
watch(
  () => props.rows.map((r) => `${r.key}:${rowState(r, props.modo)}`).join('|'),
  () => {
    for (const r of props.rows) {
      const ahora = rowState(r, props.modo)
      const antes = vistos.get(r.key)
      if (antes === ahora) continue
      vistos.set(r.key, ahora)
      marcar(antes === undefined ? llegan : cambian, r.key)
    }
  },
)
// The finished summary fades in from 0.4 only after a live turn (never on a history mount).
const fueVivo = ref(props.modo === 'live')
watch(() => props.modo, (m) => m === 'live' && (fueVivo.value = true))

function alternar(): void {
  if (!vacia.value) abierta.value = !abierta.value
}
async function verMas(): Promise<void> {
  if (todas.value) {
    todas.value = false
    return
  }
  const primera = corte.value.hidden[0]?.key
  todas.value = true
  await nextTick()
  for (const li of raiz.value?.querySelectorAll<HTMLElement>('li') ?? []) if (li.dataset.key === primera) li.focus()
}

// 14 px line icons. Fixed colours only for the failure triangle and the running ring; the rest take
// the row's text colour (the done ✓ is never dimmer than its text).
const svg = (cls: string, ...children: ReturnType<typeof h>[]) =>
  h('svg', { class: ['ico', cls], viewBox: '0 0 14 14', 'aria-hidden': 'true', focusable: 'false' }, children)
const line = { fill: 'none', stroke: 'currentColor', 'stroke-width': 1.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }
const circulo = () => h('circle', { cx: 7, cy: 7, r: 5.6, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.3 })
const anillo = (color: string) => h('circle', { cx: 7, cy: 7, r: 4.4, fill: 'none', style: { stroke: color }, 'stroke-width': 1.5 })
const ICONOS: Record<RowIcon, () => ReturnType<typeof h>> = {
  done: () => svg('hecho', h('path', { d: 'M3.2 7.4l2.5 2.5 5.1-5.6', ...line, 'stroke-width': 1.6 })),
  failed: () =>
    svg(
      'fallo',
      h('path', { d: 'M7 1.4L13.1 12.3H.9z', style: { fill: 'var(--error)', stroke: 'var(--error)' }, 'stroke-width': 0.8, 'stroke-linejoin': 'round' }),
      h('path', { d: 'M7 5.1v3.4', style: { stroke: 'var(--noche)' }, 'stroke-width': 1.7, 'stroke-linecap': 'round' }),
      h('circle', { cx: 7, cy: 10.3, r: 0.95, style: { fill: 'var(--noche)' } }),
    ),
  running: () => svg('corre', anillo('var(--contra)')),
  unfinished: () => svg('sin-terminar', anillo('var(--hueso-tenue)')),
  approved: () => svg('aprobado', circulo(), h('path', { d: 'M4.6 7.2l1.7 1.7 3.2-3.5', ...line })),
  denied: () => svg('rechazado', circulo(), h('path', { d: 'M5.1 5.1l3.8 3.8M8.9 5.1L5.1 8.9', ...line })),
  expired: () => svg('caducado', circulo(), h('path', { d: 'M7 4.3V7l1.9 1.2', ...line })),
  resolved: () => svg('resuelto', circulo(), h('path', { d: 'M5 7h4', ...line })),
}
const Icono: FunctionalComponent<{ tipo: RowIcon }> = (p) => ICONOS[p.tipo]()
Icono.props = ['tipo']
</script>

<template>
  <!-- aria-live="off": the chat's polite region (.vivos) would read every live change of the line;
       the stack speaks once, at the end of the turn (ConversacionView). -->
  <div ref="raiz" class="pila" :class="{ abierta, vivo: modo === 'live' }" aria-live="off">
    <div class="pila-in">
      <button
        type="button"
        class="linea"
        :aria-expanded="abierta"
        :aria-controls="id"
        :aria-disabled="vacia || undefined"
        @click="alternar"
      >
        <FgIcono nombre="derecha" :tam="16" class="chev" />
        <span class="capas">
          <span :key="modo === 'live' ? 'vivo' : 'fin'" class="capa" :class="{ fin: fueVivo && modo !== 'live' }">
            <span class="hueco" aria-hidden="true"><Icono :tipo="linea.icon" /></span>
            <span class="resumen" aria-hidden="true">
              <template v-for="(p, i) in linea.pieces" :key="i">
                <span v-if="i" class="sep" :class="{ 'sep-t': p.tone === 'types' }">·</span>
                <span :class="p.tone">{{ p.text }}</span>
              </template>
            </span>
            <span class="fg-solo-lector">{{ linea.spoken }}</span>
          </span>
        </span>
      </button>
      <div :id="id" class="plegable">
        <div class="dentro">
          <ol class="lista" :aria-label="modo === 'history' ? 'Pasos' : 'Pasos y lo que tardó cada uno'">
            <li
              v-for="{ row, view } in filas"
              :key="row.key"
              :data-key="row.key"
              class="paso"
              :class="{ dos: view.sub, permiso: row.kind === 'approval', llega: llegan.has(row.key), cambia: cambian.has(row.key) }"
              tabindex="-1"
            >
              <div class="paso-in">
                <div class="paso-c" aria-hidden="true">
                  <Icono :key="view.icon" :tipo="view.icon" />
                  <span class="fr" :title="view.phrase">{{ view.phrase }}</span>
                  <span class="cola">
                    <span v-if="view.word" :key="view.state" class="est" :class="view.state">{{ view.word }}</span>
                    <span v-if="view.duration !== null" class="dur">{{ view.duration }}</span>
                  </span>
                  <span v-if="view.sub" class="sub" :title="view.sub.title" dir="auto">{{ view.sub.text }}</span>
                </div>
                <span class="fg-solo-lector">{{ view.spoken }}</span>
              </div>
            </li>
          </ol>
          <FgBoton v-if="corte.hidden.length" tam="sm" class="mas" :aria-label="todas ? undefined : mas.spoken" @click="verMas">
            {{ todas ? 'Ver menos' : mas.text }}
          </FgBoton>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* The stack is its own container: the line drops the kinds below 560 px, a row wraps below 320 px. */
.pila {
  container: pila / inline-size;
  display: grid;
  grid-template-rows: 1fr;
}
.pila-in {
  min-height: 0;
}

/* ── The line ── */
.linea {
  display: flex;
  align-items: center;
  gap: 6px;
  width: fit-content;
  max-width: 100%;
  min-height: 32px;
  margin: -2px 0 0 -4px;
  padding: 6px 8px 6px 4px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--hueso-suave);
  font: inherit;
  font-size: 14px;
  line-height: 20px;
  text-align: left;
  cursor: pointer;
  position: relative;
  -webkit-tap-highlight-color: transparent;
  transition:
    color var(--t-rapido) ease,
    background-color var(--t-rapido) ease,
    transform var(--t-pulsar) var(--ease-out);
}
/* 44 px of target without taking 44 px of height. */
.linea::before {
  content: '';
  position: absolute;
  inset: -6px 0;
}
@media (hover: hover) and (pointer: fine) {
  .linea:not([aria-disabled]):hover {
    color: var(--hueso);
    background: var(--velo);
  }
  .linea:not([aria-disabled]):hover .chev {
    color: var(--hueso-suave);
  }
}
.linea:not([aria-disabled]):active {
  transform: scale(0.99);
}
.linea[aria-disabled] {
  cursor: default;
}
.linea[aria-disabled] .chev {
  opacity: 0.35;
}
.chev {
  flex: none;
  color: var(--hueso-tenue);
  transition: transform 160ms var(--ease-out);
}
.abierta .chev {
  transform: rotate(90deg);
  transition-duration: 220ms;
}
.capas {
  display: grid;
  min-width: 0;
}
.capa {
  grid-area: 1 / 1;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  white-space: nowrap;
}
/* Live, the text swaps in place; at the end the new summary comes in from 0.4. */
.capa.fin {
  transition: opacity 160ms var(--ease-out);
}
@starting-style {
  .capa.fin {
    opacity: 0.4;
  }
}
/* A fixed slot: ring, triangle or ✓, the text never shifts when the icon changes. */
.hueco {
  flex: none;
  display: grid;
  place-items: center;
  width: 16px;
}
/* Live and done alike, on one line (the reply never moves at turn_end): what runs, approvals and kinds
   ellipsize; the step count, the failures and the time stay (WCAG 1.4.10; the accessible name says it all). */
.resumen {
  display: flex;
  gap: 6px;
  min-width: 0;
}
.resumen > :is(.live, .approvals, .types) {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.count,
.failed,
.time {
  flex: none;
}
.sep {
  flex: none;
  color: var(--hueso-tenue);
}
.types {
  color: var(--hueso-tenue);
}
.time,
.dur {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  color: var(--hueso-tenue);
}
.failed,
.est.failed {
  color: var(--error);
}
@container pila (max-width: 559px) {
  .types,
  .sep-t {
    display: none;
  }
}

/* ── The list (Cortina: height and fade, one curve) ── */
.plegable {
  display: grid;
  grid-template-rows: 0fr;
  visibility: hidden;
  transition:
    grid-template-rows 160ms var(--ease-out),
    visibility 0s linear 160ms;
}
.abierta .plegable {
  grid-template-rows: 1fr;
  visibility: visible;
  transition:
    grid-template-rows 220ms var(--ease-out),
    visibility 0s;
}
/* 6 px of room (given back by the margin) so the focus ring is never clipped by `overflow`. */
.dentro {
  min-height: 0;
  overflow: hidden;
  padding: 6px;
  margin: -6px;
  opacity: 0;
  transition: opacity 100ms var(--ease-out);
}
.abierta .dentro {
  opacity: 1;
  transition: opacity 160ms var(--ease-out);
}
.lista {
  list-style: none;
  display: flex;
  flex-direction: column;
  width: fit-content;
  min-width: min(100%, 360px);
  max-width: min(100%, 560px);
  margin: 2px 0 4px;
  padding: 0 0 0 22px;
}
.paso {
  display: grid;
  grid-template-rows: 1fr;
}
.paso:focus-visible {
  outline-offset: 0;
}
.paso-in {
  min-height: 0;
  overflow: hidden;
}
.paso-c {
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr) auto auto;
  column-gap: 10px;
  align-items: center;
  padding: 5px 0;
  font-size: 13.5px;
  line-height: 20px;
  color: var(--hueso-suave);
}
.paso-c > .ico {
  justify-self: center;
}
.fr {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cola {
  display: contents;
}
.est,
.dur {
  font-size: 13px;
  white-space: nowrap;
}
.est.running {
  color: var(--hueso-tenue);
}
.dur {
  grid-column: 4;
  text-align: right;
}
.dos .paso-c {
  align-items: start;
}
.dos .paso-c > .ico {
  margin-top: 3px;
}
/* Long things (a clean name, an approval) never widen the list: cut or wrapped inside it. */
.sub {
  grid-column: 2 / -1;
  grid-row: 2;
  width: 0;
  min-width: 100%;
  font-size: 12.5px;
  line-height: 18px;
  color: var(--hueso-tenue);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.permiso .fr {
  width: 0;
  min-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
}
.permiso .sub {
  white-space: normal;
  overflow-wrap: anywhere;
}
.dentro .mas {
  margin-top: 4px;
  padding: 0 10px;
  font-size: 13px;
}
@media (pointer: coarse) {
  .dentro .mas {
    min-height: 44px;
  }
}
@container pila (max-width: 319px) {
  /* 200 % zoom on a phone: the line wraps rather than hide the count, failures or time. */
  .capa {
    align-items: start;
  }
  .hueco {
    height: 20px;
  }
  .resumen {
    flex-wrap: wrap;
    row-gap: 0;
  }
  .paso-c {
    grid-template-columns: 16px minmax(0, 1fr);
  }
  .paso:not(.permiso) .fr {
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .cola {
    grid-column: 2;
    display: flex;
    gap: 10px;
  }
  .cola:empty {
    display: none;
  }
  .dur {
    grid-column: auto;
  }
  .sub {
    grid-row: auto;
  }
}

/* A new step grows and fades in place; a step that changes state fades its icon and word. */
.paso.llega {
  transition:
    grid-template-rows 200ms var(--ease-out),
    opacity 200ms var(--ease-out);
}
.paso.cambia .ico,
.paso.cambia .est {
  transition: opacity 160ms var(--ease-out);
}
@starting-style {
  .paso.llega {
    grid-template-rows: 0fr;
    opacity: 0;
  }
  .paso.cambia .ico,
  .paso.cambia .est {
    opacity: 0;
  }
}

/* No steps at the end of the turn: the stack closes like the list, then leaves (Transition "pila"). */
.pila-leave-active {
  transition:
    grid-template-rows 160ms var(--ease-out),
    margin-bottom 160ms var(--ease-out),
    opacity 100ms var(--ease-out);
}
.pila-leave-active > .pila-in {
  overflow: hidden;
}
.pila-leave-to {
  grid-template-rows: 0fr;
  margin-bottom: -6px; /* the gap of .mensaje (MensajeConversacion) leaves with it */
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  /* The space opens and closes at once; opening and a new step only fade; no rotation, no scale. */
  .plegable,
  .abierta .plegable,
  .chev,
  .dentro,
  .pila-leave-active {
    transition: none;
  }
  /* !important: base.css cuts every transition to 1 ms under reduced motion; these fades stay. */
  .abierta .dentro,
  .paso.llega,
  .capa.fin {
    transition: opacity 160ms var(--ease-out);
    transition-duration: 160ms !important;
  }
  .linea {
    transition:
      color var(--t-rapido) ease,
      background-color var(--t-rapido) ease;
  }
  .linea:not([aria-disabled]):active {
    transform: none;
  }
}
</style>
