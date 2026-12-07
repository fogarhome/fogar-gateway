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
    <p v-else-if="texto || escribiendo" class="texto" :class="{ escribiendo }">{{ texto }}</p>
    <p v-else-if="!aviso" class="texto fg-tenue">(sin texto)</p>
    <p v-if="escribiendo && progreso" class="progreso fg-meta" aria-hidden="true">{{ progreso }}</p>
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
  max-width: 72ch;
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
.markdown :deep(a:not(.tarjeta)) {
  text-decoration: underline;
  text-decoration-color: var(--hueso-tenue);
  text-underline-offset: 3px;
}
.markdown :deep(a:not(.tarjeta):hover) {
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
.markdown :deep(.tabla) {
  overflow-x: auto;
}
/* En qué está Fogar antes de escribir: una línea tenue bajo el cursor, sin ocupar su sitio. */
.progreso {
  overflow-wrap: anywhere;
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
