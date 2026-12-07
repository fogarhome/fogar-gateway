<script setup lang="ts">
// A closed approval in the chat history: one quiet line under the turn that asked for it
// («✓ Ejecutar un comando · Aprobado por Ana.»). The pending card lives above the message box.
import { computed } from 'vue'
import { outcomeText, type Approval } from '@/lib/approvals'

const props = defineProps<{ approval: Approval }>()
// Not closed but past its time plus the grace: OpenClaw's result was lost; it expired.
const outcome = computed(() => props.approval.outcome ?? 'expired')
const MARK = { approved: '✓', denied: '✕', expired: '·', resolved: '·' } as const
</script>

<template>
  <p class="recibo fg-meta" :class="outcome">
    <span class="marca" aria-hidden="true">{{ MARK[outcome] }}</span>
    <span class="que">{{ approval.title }}</span>
    <span aria-hidden="true">·</span>
    <span>{{ outcomeText({ outcome, by: approval.by }) }}</span>
  </p>
</template>

<style scoped>
.recibo {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin: -12px 0 0;
  padding-left: 16px;
  font-size: 13px;
  min-width: 0;
}
.que {
  unicode-bidi: isolate;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.marca {
  flex: none;
  font-weight: 600;
}
.approved .marca {
  color: var(--correcto);
}
.denied .marca {
  color: var(--error);
}
</style>
