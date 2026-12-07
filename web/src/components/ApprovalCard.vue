<script setup lang="ts">
// One approval in the chat (docs/client-protocol.md §20): what OpenClaw wants to do, its risk, the time
// left and «Aprobar» / «Rechazar». Once closed it stays as one line («Aprobado por Ana»). Everything from
// OpenClaw is shown as text, never as Markdown or HTML. Announcements go through the view's single live
// region, not here, so each change is read once.
import { computed } from 'vue'
import { outcomeText, timeLeft, type Approval, type ApprovalDecision } from '@/lib/approvals'
import FgBoton from './FgBoton.vue'

const props = defineProps<{ approval: Approval; now: number }>()
const emit = defineEmits<{ answer: [decision: ApprovalDecision] }>()

const a = computed(() => props.approval)
const left = computed(() => (a.value.outcome ? null : timeLeft(a.value.expiresAt, props.now)))
// Past its time but OpenClaw has not closed it yet: no buttons, its `approval_resolved` is on its way.
const open = computed(() => !a.value.outcome && left.value !== null)
const titleId = computed(() => `aprobacion-${a.value.id}`)
</script>

<template>
  <section class="aprobacion" :class="{ alto: a.risk === 'high', cerrada: !open }" :aria-labelledby="titleId">
    <header class="cabecera">
      <span class="quien fg-meta">Fogar pide permiso</span>
      <span v-if="a.risk === 'high'" class="riesgo">Riesgo alto · la aprueba un administrador</span>
    </header>
    <h3 :id="titleId" class="titulo">{{ a.title }}</h3>
    <p v-if="a.summary" class="resumen" :class="{ comando: a.kind === 'exec' }">{{ a.summary }}</p>

    <p v-if="a.outcome" class="resultado" :class="a.outcome">{{ outcomeText(a) }}</p>
    <template v-else-if="open">
      <div class="acciones">
        <FgBoton
          variante="principal"
          tam="sm"
          :ocupado="a.answering === 'approve'"
          :disabled="!!a.answering"
          @click="emit('answer', 'approve')"
          >Aprobar</FgBoton
        >
        <FgBoton tam="sm" :ocupado="a.answering === 'deny'" :disabled="!!a.answering" @click="emit('answer', 'deny')"
          >Rechazar</FgBoton
        >
        <span class="tiempo fg-meta">Caduca en {{ left }}</span>
      </div>
      <p v-if="a.error" class="error" role="alert">{{ a.error }}</p>
    </template>
    <p v-else class="resultado fg-meta">Caducando…</p>
  </section>
</template>

<style scoped>
.aprobacion {
  --tono: var(--contra);
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 16px;
  border-radius: var(--radio-bloque);
  background: var(--piedra-alta);
  box-shadow: inset 3px 0 0 var(--tono);
}
.aprobacion.alto {
  --tono: var(--error);
}
.aprobacion.cerrada {
  --tono: var(--veta);
  background: var(--piedra);
}
.cabecera {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 12px;
}
.riesgo {
  font-size: 12px;
  font-weight: 550;
  color: var(--tono);
}
.titulo {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  unicode-bidi: isolate;
  overflow-wrap: anywhere;
}
.resumen {
  margin: 0;
  color: var(--hueso-suave);
  font-size: 14px;
  unicode-bidi: plaintext;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.resumen.comando {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--noche);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 13px;
  direction: ltr;
  unicode-bidi: isolate;
}
.acciones {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.tiempo {
  font-variant-numeric: tabular-nums;
}
.resultado {
  margin: 0;
  font-size: 14px;
}
.resultado.approved {
  color: var(--correcto);
}
.resultado.denied {
  color: var(--error);
}
.error {
  margin: 0;
  color: var(--error);
  font-size: 14px;
}
</style>
