<script setup lang="ts">
// Un mensaje de una conversación: quién, cuándo y el texto (nunca HTML). Lo de la persona va tal cual
// en un bloque de piedra; lo de Fogar, en Markdown sobre la noche (`MarkdownTexto`). Una respuesta que
// llega lleva el cursor al final; una que no terminó bien dice por qué debajo.
import MarkdownTexto from './MarkdownTexto'

defineProps<{
  quien: string
  propio: boolean
  texto: string
  hora?: string | null
  /** Fogar habló sin que le preguntaran (push). */
  push?: boolean
  escribiendo?: boolean
  /** En qué está mientras escribe (`turn_progress`), en una frase corta. */
  progreso?: string | null
  /** Por qué no terminó (motivo de `turn_end`). */
  aviso?: string | null
}>()
</script>

<template>
  <article class="mensaje" :class="{ propio, push }">
    <p class="cab fg-meta">
      <span class="quien">{{ quien }}</span><template v-if="push"> · sin que le preguntaras</template><template v-if="hora"> · <time>{{ hora }}</time></template>
    </p>
    <MarkdownTexto v-if="!propio && texto" class="texto" :class="{ escribiendo }" :text="texto" :tarjetas="!escribiendo" />
    <!-- No text yet: what it is doing IS the message (no lone caret block above a tiny line). -->
    <p v-else-if="escribiendo && !propio" class="trabajando" aria-hidden="true">{{ progreso || 'Pensando…' }}</p>
    <p v-else-if="texto || escribiendo" class="texto" :class="{ escribiendo }">{{ texto }}</p>
    <p v-else-if="!aviso" class="texto fg-tenue">(sin texto)</p>
    <p v-if="escribiendo && progreso && texto" class="progreso fg-meta" aria-hidden="true">{{ progreso }}</p>
    <!-- Sin región viva propia: el progreso lo anuncia ConversacionView en una sola, fuera de `.vivos`
         (regiones anidadas se anuncian dos veces). -->
    <p v-if="aviso" class="aviso">{{ aviso }}</p>
  </article>
</template>

<style scoped>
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
/* A table scrolls sideways inside the message rather than squeezing its columns. */
.markdown :deep(.tabla) {
  max-width: 100%;
  overflow-x: auto;
  border-radius: var(--radio-nodo);
  box-shadow: inset 0 0 0 1px var(--veta);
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
  .trabajando {
    animation: none !important;
    background: none !important;
    -webkit-text-fill-color: currentColor !important;
  }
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
