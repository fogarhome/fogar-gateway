<script setup lang="ts">
// A GitHub PR or issue in one of Fogar's messages, as a compact badge: icon + `repo#n`, coloured by
// state. Everything on it comes from the URL itself, so every link gets one with no request and no cap.
// The state and title are asked for (`/links/preview`) only once the badge is on screen; until they
// arrive, or if GitHub never answers, the badge stays neutral. Hover or keyboard focus shows the
// detail (title, state, full name). The state is said in text too, never by colour alone.
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { linkPreview, parseGithubLink, refLabel, type LinkPreview } from '@/lib/linkPreview'
import FgIcono, { type IconoNombre } from './FgIcono.vue'

const props = defineProps<{ href: string }>()
const gh = computed(() => parseGithubLink(props.href)!)
const preview = ref<LinkPreview | null>(null)

// User-facing (es).
const STATE_TEXT = { open: 'Abierta', draft: 'Borrador', merged: 'Fusionada', closed: 'Cerrada' } as const
const KIND_TEXT = { pr: 'PR', issue: 'Issue' } as const

const state = computed(() => preview.value?.state ?? null)
const icon = computed<IconoNombre>(() => {
  if (gh.value.kind === 'issue') return state.value === 'closed' ? 'issue-cerrada' : 'issue'
  if (state.value === 'merged') return 'pr-fusionada'
  if (state.value === 'draft') return 'pr-borrador'
  if (state.value === 'closed') return 'pr-cerrada'
  return 'pr'
})
const label = computed(() => refLabel(gh.value))
const fullName = computed(() => `${gh.value.owner}/${gh.value.repo}#${gh.value.number}`)
// What a screen reader hears, in one go: kind, name and, once known, state and title.
const spoken = computed(() =>
  [`${KIND_TEXT[gh.value.kind]} ${fullName.value}`, state.value && STATE_TEXT[state.value], preview.value?.title]
    .filter(Boolean)
    .join(', '),
)

// Ask for the state only once the badge is visible: a message with forty links spends nothing on
// the ones nobody scrolls to (the gateway asks GitHub without a token: 60 an hour).
const el = useTemplateRef<HTMLAnchorElement>('el')
let observer: IntersectionObserver | null = null
async function load(): Promise<void> {
  const href = props.href
  const p = await linkPreview(href)
  if (props.href === href) preview.value = p
}
// A re-used badge pointed elsewhere: forget the old state and ask again.
watch(
  () => props.href,
  () => {
    preview.value = null
    void load()
  },
)
onMounted(() => {
  if (typeof IntersectionObserver === 'undefined' || !el.value) return void load()
  observer = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) {
      observer?.disconnect()
      observer = null
      void load()
    }
  }, { rootMargin: '200px' })
  observer.observe(el.value)
})
// The detail floats above everything (`position: fixed`): a table or a scrolling block around the
// badge would clip it otherwise. Visual only: the accessible name already says all of it. It is
// placed once and closes on any scroll or resize rather than drifting away from its badge.
const TIP_H = 96 // room it needs below; otherwise it opens above
const tip = ref<{ top?: number; bottom?: number; left: number } | null>(null)
function show(): void {
  const r = el.value?.getBoundingClientRect()
  if (!r) return
  const left = Math.max(8, Math.min(r.left, window.innerWidth - 328)) // never off the left edge on narrow screens
  tip.value = r.bottom + 6 + TIP_H > window.innerHeight
    ? { bottom: window.innerHeight - r.top + 6, left }
    : { top: r.bottom + 6, left }
  window.addEventListener('scroll', hide, { capture: true, passive: true })
  window.addEventListener('resize', hide, { passive: true })
}
function hide(): void {
  tip.value = null
  window.removeEventListener('scroll', hide, { capture: true })
  window.removeEventListener('resize', hide)
}
onBeforeUnmount(() => {
  observer?.disconnect()
  hide()
})
</script>

<template>
  <a
    ref="el"
    class="badge"
    :class="state ?? 'unknown'"
    :href="href"
    target="_blank"
    rel="noopener noreferrer nofollow"
    :aria-label="spoken"
    @mouseenter="show"
    @mouseleave="hide"
    @focus="show"
    @blur="hide"
    @keydown.esc="hide"
  >
    <FgIcono :nombre="icon" :tam="14" class="icon" />
    <span class="ref">{{ label }}</span>
  </a>
  <Teleport to="body">
    <div
      v-if="tip"
      class="gh-tip"
      aria-hidden="true"
      :style="{ top: tip.top === undefined ? 'auto' : `${tip.top}px`, bottom: tip.bottom === undefined ? 'auto' : `${tip.bottom}px`, left: `${tip.left}px` }"
    >
      <p class="gh-tip-name">{{ fullName }}</p>
      <p v-if="preview" class="gh-tip-title">{{ preview.title }}</p>
      <p class="gh-tip-state" :class="state ?? 'unknown'">
        {{ KIND_TEXT[gh.kind] }}<template v-if="state"> · {{ STATE_TEXT[state] }}</template>
      </p>
    </div>
  </Teleport>
</template>

<style scoped>
.badge {
  --tone: var(--hueso-tenue);
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 1px 8px 1px 6px;
  border-radius: var(--radio-pildora);
  background: var(--velo);
  color: var(--hueso);
  font-size: 0.875em;
  font-weight: 550;
  line-height: 1.6;
  vertical-align: baseline;
  white-space: nowrap;
  text-decoration: none;
  transition: background-color var(--t-rapido) var(--ease-out);
}
.badge:hover,
.badge:focus-visible {
  background: var(--velo-alto);
}
.badge:focus-visible {
  outline: 2px solid var(--hueso);
  outline-offset: 2px;
}
/* Brand colours by state; green/purple/red read as GitHub's without copying its exact hues. */
.badge.open {
  --tone: var(--contra);
}
.badge.draft {
  --tone: var(--no-disponible);
}
.badge.merged {
  --tone: var(--fusionada);
}
.badge.closed {
  --tone: var(--error);
}
.icon {
  flex: none;
  color: var(--tone);
}
.ref {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  font-variant-numeric: tabular-nums;
}
@media (prefers-reduced-motion: reduce) {
  .badge {
    transition: none;
  }
}
</style>

<style>
/* The detail lives in <body> (Teleport): not scoped. */
.gh-tip {
  position: fixed;
  z-index: 50;
  width: max-content;
  max-width: min(320px, calc(100vw - 16px));
  padding: 10px 12px;
  border-radius: var(--radio-nodo);
  background: var(--piedra-alta);
  box-shadow: inset 0 0 0 1px var(--veta), 0 12px 28px -12px rgb(0 0 0 / 0.7);
  pointer-events: none;
}
.gh-tip p {
  margin: 0;
}
.gh-tip-name {
  font-size: 12px;
  color: var(--hueso-tenue);
}
.gh-tip-title {
  margin-top: 4px !important;
  font-size: 14px;
  font-weight: 550;
  line-height: 1.35;
  color: var(--hueso);
  unicode-bidi: isolate;
  overflow-wrap: anywhere;
}
.gh-tip-state {
  margin-top: 6px !important;
  font-size: 12px;
  font-weight: 550;
  color: var(--hueso-suave);
}
.gh-tip-state.open {
  color: var(--contra);
}
.gh-tip-state.merged {
  color: var(--fusionada);
}
.gh-tip-state.closed {
  color: var(--error);
}
</style>
