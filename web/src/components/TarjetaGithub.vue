<script setup lang="ts">
// Un enlace a una PR o issue de GitHub en un mensaje de Fogar: mientras no hay vista previa (o si no la
// hay nunca) se ve el enlace normal (el slot); con ella, una pastilla con icono, `repo#n`, título y
// estado. El estado va en texto además de en color.
import { ref, watch } from 'vue'
import { linkPreview, type LinkPreview } from '@/lib/linkPreview'
import FgIcono from './FgIcono.vue'

const props = defineProps<{ href: string }>()
const preview = ref<LinkPreview | null>(null)

const STATE_TEXT = { open: 'Abierta', draft: 'Borrador', merged: 'Fusionada', closed: 'Cerrada' } as const

watch(
  () => props.href,
  async (href) => {
    preview.value = null
    const p = await linkPreview(href)
    if (props.href === href) preview.value = p
  },
  { immediate: true },
)
</script>

<template>
  <a
    v-if="preview"
    class="tarjeta"
    :class="preview.state"
    :href="href"
    target="_blank"
    rel="noopener noreferrer nofollow"
  >
    <FgIcono :nombre="preview.kind" :tam="15" class="icono" />
    <span class="ref">{{ preview.repo }}#{{ preview.number }}</span>
    <span class="titulo">{{ preview.title }}</span>
    <span class="estado">{{ STATE_TEXT[preview.state] }}</span>
  </a>
  <slot v-else />
</template>

<style scoped>
.tarjeta {
  --tono: var(--contra);
  display: inline-flex;
  align-items: center;
  gap: 7px;
  max-width: 100%;
  padding: 3px 10px 3px 8px;
  border-radius: var(--radio-pildora);
  background: var(--piedra-alta);
  box-shadow: inset 0 0 0 1px var(--veta);
  vertical-align: middle;
  line-height: 1.4;
  white-space: nowrap;
  transition: box-shadow var(--t-rapido) var(--ease-out);
}
.tarjeta:hover {
  box-shadow: inset 0 0 0 1px var(--hueso-tenue);
}
.tarjeta.draft {
  --tono: var(--no-disponible);
}
.tarjeta.merged {
  --tono: var(--correcto);
}
.tarjeta.closed {
  --tono: var(--error);
}
.icono {
  flex: none;
  color: var(--tono);
}
.ref {
  flex: none;
  font-size: 13px;
  color: var(--hueso-suave);
}
.titulo {
  unicode-bidi: isolate;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.estado {
  flex: none;
  font-size: 12px;
  font-weight: 550;
  color: var(--tono);
}
@media (prefers-reduced-motion: reduce) {
  .tarjeta {
    transition: none;
  }
}
</style>
