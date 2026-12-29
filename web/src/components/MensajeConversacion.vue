<script setup lang="ts">
// Un mensaje de una conversación: quién, cuándo y el texto (nunca HTML). Lo de la persona va tal cual
// en un bloque de piedra; lo de Fogar, en Markdown sobre la noche (`MarkdownTexto`), con sus pasos donde
// ocurrieron (los de antes del texto, encima; los de después, debajo). Una respuesta que llega lleva el
// cursor al final; una que no terminó bien dice por qué debajo.
import { computed, ref, watch } from 'vue'
import { replyPieces, type StackMode, type StackRow } from '@/lib/toolStack'
import MarkdownTexto from './MarkdownTexto'
import ToolStack from './ToolStack.vue'

export interface Pila {
  rows: StackRow[]
  modo: StackMode
  startedAt?: number | null
  endedAt?: number | null
}

const props = defineProps<{
  quien: string
  propio: boolean
  texto: string
  /** Cuántos archivos lleva el mensaje de una persona. */
  adjuntos?: number
  hora?: string | null
  /** Fogar habló sin que le preguntaran (push). */
  push?: boolean
  escribiendo?: boolean
  /** En qué está mientras escribe (`turn_progress`), en una frase corta. */
  progreso?: string | null
  /** Por qué no terminó (motivo de `turn_end`). */
  aviso?: string | null
  /** The end-of-turn sentence (ConversacionView) already says it: the notice is not read again. */
  avisoCallado?: boolean
  /** Lo que hizo para responder (docs/ui/tool-stack.md): en vivo desde `turn_start`, o del historial. */
  pila?: Pila | null
}>()
// Once live: the time and the reply's first words fade in when they appear (never on a history mount).
const fueVivo = ref(props.pila?.modo === 'live')
watch(() => props.pila?.modo, (m) => m === 'live' && (fueVivo.value = true))
// Each group of steps is its own stack at its place in the text. It stays live while nothing follows it
// (or one of its steps still runs); one group alone keeps the turn's times, several each their own span.
// With no steps, a live turn ends in an empty stack («Pensando»), the same `g0` its first step fills.
const piezas = computed(() => {
  const p = props.pila
  if (props.propio || !p) return null
  const pieces = replyPieces(props.texto, p.rows).filter((x) => x.kind === 'steps' || x.text.trim())
  if (!p.rows.length) pieces.push({ kind: 'steps', key: 'g0', rows: [], at: props.texto.length })
  const grupos = pieces.filter((x) => x.kind === 'steps').length
  return pieces.map((x, i) => {
    if (x.kind === 'text') return { ...x, ultimo: i === pieces.length - 1 }
    const vivo = p.modo === 'live' && (i === pieces.length - 1 || x.rows.some((r) => r.kind === 'step' && r.state === 'running'))
    const modo: StackMode = p.modo === 'live' ? (vivo ? 'live' : 'done') : p.modo
    if (grupos === 1) return { ...x, pila: { rows: x.rows, modo, startedAt: p.startedAt, endedAt: p.endedAt } }
    const pasos = x.rows.flatMap((r) => (r.kind === 'step' ? [r] : []))
    const desde = pasos.length ? Math.min(...pasos.map((r) => r.since)) : null
    const fins = pasos.map((r) => (r.ms == null ? null : r.since + r.ms))
    const hasta = fins.length && fins.every((f) => f != null) ? Math.max(...(fins as number[])) : null
    return { ...x, pila: { rows: x.rows, modo, startedAt: desde, endedAt: hasta } }
  })
})
const articulo = ref<HTMLElement | null>(null)
const guardarFoco = (el: Element) => el.contains(document.activeElement) && articulo.value?.focus()
</script>

<template>
  <article ref="articulo" class="mensaje" :class="{ propio, push }" tabindex="-1">
    <p class="cab fg-meta">
      <span class="quien">{{ quien }}</span><template v-if="push"> · sin que le preguntaras</template><span v-if="hora" class="hora" :class="{ llega: fueVivo, oculta: pila?.modo === 'live' }"> · <time>{{ hora }}</time></span>
    </p>
    <slot v-if="adjuntos" name="adjuntos">
      <p class="adjuntos fg-meta">{{ adjuntos === 1 ? 'Archivo adjunto' : `${adjuntos} archivos adjuntos` }}</p>
    </slot>
    <template v-if="piezas">
      <template v-for="pz in piezas" :key="pz.key">
        <!-- An empty stack is only for a live turn: one that ends without steps closes it, then it leaves. -->
        <Transition v-if="pz.kind === 'steps'" name="pila" @before-leave="guardarFoco">
          <ToolStack v-if="pz.rows.length || pz.pila.modo === 'live'" v-bind="pz.pila" />
        </Transition>
        <MarkdownTexto
          v-else
          class="texto"
          :class="{ escribiendo: escribiendo && pz.ultimo, llega: pila?.modo === 'live' }"
          :text="pz.text"
          :tarjetas="!escribiendo"
        />
      </template>
      <p v-if="!texto && !aviso && !escribiendo" class="texto fg-tenue">(sin texto)</p>
    </template>
    <MarkdownTexto v-else-if="!propio && texto" class="texto" :class="{ escribiendo, llega: pila?.modo === 'live' }" :text="texto" :tarjetas="!escribiendo" />
    <!-- No text yet: what it is doing IS the message (no lone caret block above a tiny line); with a
         stack, its line says it. -->
    <p v-else-if="escribiendo && !propio && !pila" class="trabajando" aria-hidden="true">{{ progreso || 'Pensando…' }}</p>
    <p v-else-if="texto || (escribiendo && !pila)" class="texto" :class="{ escribiendo }">{{ texto }}</p>
    <p v-else-if="!aviso && !escribiendo && !adjuntos" class="texto fg-tenue">(sin texto)</p>
    <p v-if="escribiendo && progreso && texto && !pila" class="progreso fg-meta" aria-hidden="true">{{ progreso }}</p>
    <!-- Sin región viva propia: el progreso lo anuncia ConversacionView en una sola, fuera de `.vivos`
         (regiones anidadas se anuncian dos veces). -->
    <p v-if="aviso" class="aviso" :aria-live="avisoCallado ? 'off' : undefined">{{ aviso }}</p>
  </article>
</template>

<style scoped>
.mensaje:focus {
  outline: none; /* only holds the focus a leaving stack had */
}
.mensaje {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  max-width: 72ch;
}
/* Fogar's answers may carry tables and code: they get the column's width; their prose stays at a
   readable measure (below). */
.mensaje:not(.propio) {
  max-width: 100%;
}
.propio {
  align-self: flex-start;
  padding: 12px 16px;
  border-radius: var(--radio-bloque);
  background: var(--piedra-alta);
}
/* Fogar empezó a hablar: la brasa junto a su nombre. */
.push .quien::before {
  content: '';
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-right: 7px;
  vertical-align: 1px;
  border-radius: 50%;
  background: var(--llama);
}
.cab {
  margin: 0;
}
.quien {
  color: var(--hueso-suave);
  font-weight: 550;
}
/* At the end of a live turn the time, and when it starts the reply, fade in where they are. */
.hora.oculta {
  opacity: 0;
}
.hora.llega {
  transition: opacity var(--t-rapido) var(--ease-out);
}
.texto.llega {
  transition: opacity 200ms var(--ease-out);
}
@starting-style {
  .hora.llega,
  .texto.llega {
    opacity: 0;
  }
}
.texto {
  margin: 0;
  font-size: 16px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
p.escribiendo::after,
.markdown.escribiendo > :last-child::after {
  content: '';
  display: inline-block;
  width: 8px;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: -0.15em;
  border-radius: 2px;
  background: var(--hueso-suave);
  animation: latido 1s steps(2, start) infinite;
}
@keyframes latido {
  to {
    visibility: hidden;
  }
}
/* Markdown de Fogar: el ritmo de un párrafo de chat, sin titulares grandes ni cajas de más. */
.markdown {
  white-space: normal;
  /* `anywhere` (inherited from .texto) lets the browser shrink a table column to one letter: words
     only break when they do not fit on a line at all. */
  overflow-wrap: break-word;
}
.markdown > :deep(:is(p, ul, ol, blockquote, .titulo)) {
  max-width: 72ch;
}
.markdown > :deep(* + *) {
  margin-top: 10px;
}
.markdown :deep(:is(p, li, td, th)) {
  white-space: pre-wrap;
}
.markdown :deep(:is(p, ul, ol, pre, blockquote, hr, .titulo)) {
  margin-bottom: 0;
}
.markdown > :deep(:first-child) {
  margin-top: 0;
}
.markdown :deep(.titulo) {
  font: 600 16px/1.35 var(--font-texto);
}
.markdown :deep(:is(ul, ol)) {
  padding-left: 1.4em;
}
.markdown :deep(li + li) {
  margin-top: 4px;
}
.markdown :deep(a:not(.badge)) {
  text-decoration: underline;
  text-decoration-color: var(--hueso-tenue);
  text-underline-offset: 3px;
}
.markdown :deep(a:not(.badge):hover) {
  text-decoration-color: var(--hueso);
}
/* Un U+202E del texto de un enlace no puede dar la vuelta al host que se enseña al lado. */
.markdown :deep(:is(a, .host)) {
  unicode-bidi: isolate;
}
.markdown :deep(.host) {
  font-size: 13px;
  color: var(--hueso-tenue);
}
.markdown :deep(:not(pre) > code) {
  padding: 1px 5px;
  border-radius: 6px;
  background: var(--velo);
}
.markdown :deep(pre) {
  padding: 10px 12px;
  border-radius: var(--radio-nodo);
  background: var(--piedra);
  box-shadow: inset 0 0 0 1px var(--veta);
  overflow-x: auto;
  line-height: 1.45;
}
.markdown :deep(blockquote) {
  margin-left: 0;
  margin-right: 0;
  padding-left: 12px;
  border-left: 2px solid var(--veta);
  color: var(--hueso-suave);
}
.markdown :deep(hr) {
  border: 0;
  border-top: 1px solid var(--veta);
}
/* A table scrolls sideways inside the message rather than squeezing its columns, capped at 860 px.
   Scroll hint: a light edge where columns hide (the covers ride with the content, the edges stay). */
.markdown :deep(.tabla) {
  width: fit-content;
  max-width: min(100%, 860px);
  overflow-x: auto;
  border-radius: var(--radio-nodo);
  box-shadow: inset 0 0 0 1px var(--veta);
  background:
    linear-gradient(to right, var(--noche) 40%, transparent) left / 28px 100% no-repeat local,
    linear-gradient(to left, var(--noche) 40%, transparent) right / 28px 100% no-repeat local,
    radial-gradient(farthest-side at 0 50%, rgb(236 230 220 / 0.16), transparent) left / 12px 100% no-repeat scroll,
    radial-gradient(farthest-side at 100% 50%, rgb(236 230 220 / 0.16), transparent) right / 12px 100% no-repeat scroll;
}
.markdown :deep(.tabla:focus-visible) {
  outline: 2px solid var(--hueso);
  outline-offset: 2px;
}
.markdown :deep(.tabla table) {
  width: auto;
  min-width: 100%;
  font-size: 14px;
}
.markdown :deep(.tabla :is(th, td)) {
  padding: 7px 12px;
  white-space: normal;
  overflow-wrap: normal;
  vertical-align: top;
  line-height: 1.45;
}
.markdown :deep(.tabla th) {
  padding-top: 9px;
  white-space: nowrap;
  background: var(--piedra);
}
.markdown :deep(.tabla tr:first-child td) {
  border-top-color: var(--veta);
}
/* The first column usually names things (a repo, a device): never wrapped mid-name. */
.markdown :deep(.tabla td:first-child) {
  white-space: nowrap; /* a long first column scrolls sideways (.tabla), never one letter per line */
}
/* En qué está Fogar antes de escribir: una línea tenue bajo el cursor, sin ocupar su sitio. */
.progreso {
  overflow-wrap: anywhere;
}
/* Before the first words: the progress line in body size, with a slow sheen running through it. */
.trabajando {
  margin: 0;
  font-size: 15px;
  line-height: 1.55;
  color: var(--hueso-tenue);
  align-self: flex-start;
}
/* The sheen only where text clipping exists and colours are ours: plain text otherwise. */
@supports (background-clip: text) or (-webkit-background-clip: text) {
  @media (forced-colors: none) {
    .trabajando {
      background: linear-gradient(90deg, var(--hueso-tenue) 0%, var(--hueso) 50%, var(--hueso-tenue) 100%) 0 0 / 200% 100%;
      -webkit-background-clip: text;
      background-clip: text;
      -webkit-text-fill-color: transparent;
      animation: brillo 2.2s linear infinite;
    }
  }
}
@keyframes brillo {
  from {
    background-position: 100% 0;
  }
  to {
    background-position: -100% 0;
  }
}
@media (prefers-reduced-motion: reduce) {
  /* Fades stay under reduced motion (tool-stack.md §7); base.css would cut them to 1 ms. */
  .hora.llega,
  .texto.llega {
    transition-duration: 200ms !important;
  }
  .trabajando {
    animation: none !important;
    background: none !important;
    -webkit-text-fill-color: currentColor !important;
  }
}
.adjuntos {
  margin: 0;
}
.aviso {
  margin: 0;
  font-size: 13px;
  color: var(--hueso-suave);
}
.aviso::before {
  content: '';
  display: inline-block;
  width: 9px;
  height: 9px;
  margin-right: 7px;
  vertical-align: 0;
  border: 1.5px solid var(--degradado);
  transform: rotate(45deg) scale(0.85);
}
</style>
