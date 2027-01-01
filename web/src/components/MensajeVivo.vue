<script setup lang="ts">
import { computed } from 'vue'
import type { Attachment } from '@/api/types'
import { endReasonText, progressText, type ChatLine } from '@/lib/chat'
import { formatClock } from '@/lib/format'
import AdjuntosMensaje from './AdjuntosMensaje.vue'
import FgBoton from './FgBoton.vue'
import MensajeConversacion, { type Pila } from './MensajeConversacion.vue'

// Una línea del chat en vivo. Cada una calcula lo suyo: un token nuevo solo vuelve a pintar la
// respuesta que lo recibe, no toda la conversación.
// Un mensaje pendiente (5.0) se puede quitar, lo enviara quien lo enviara; el primero de la cola
// también puede pasar ya («Enviar ahora»: para lo que se está respondiendo).
const props = defineProps<{ linea: ChatLine; ahora: Date; primeroEnCola?: boolean; conversacion: string }>()
defineEmits<{ quitar: [id: string]; ahora: [] }>()

const aviso = computed(() => {
  const l = props.linea
  if (l.unsent) return 'No se envió: no se pudo reabrir la conversación.'
  if (l.messageState === 'pending') return 'En cola: espera a que termine la respuesta en curso.'
  if (l.messageState === 'withdrawn') return 'Quitado: no llegó a Fogar.'
  if (l.state !== 'ended') return null
  return [l.otherConversation ? 'Es de otra conversación del panel.' : null, endReasonText(l)].filter(Boolean).join(' ') || null
})
// Mientras Fogar no escribe: en qué está («Pensando…», «Usando …»).
const progreso = computed(() => {
  const l = props.linea
  return l.state === 'streaming' && l.progress ? progressText(l.progress) : null
})
// Its tool stack, from `turn_start` to the end (docs/ui/tool-stack.md).
const pila = computed<Pila | null>(() => {
  const l = props.linea
  if (l.role !== 'assistant' || !l.steps) return null
  return { rows: l.steps, modo: l.state === 'streaming' ? 'live' : 'done', startedAt: l.startedAt ?? null, endedAt: l.endedAt ?? null }
})
// Los de una respuesta pueden ser de varios mensajes, y cada uno se pide con el suyo; uno pendiente quizá no lo diga.
const archivos = computed(() => {
  const grupos = new Map<string, Attachment[]>()
  for (const a of props.linea.attachments ?? []) {
    const id = a.message_id ?? props.linea.messageId ?? ''
    grupos.set(id, [...(grupos.get(id) ?? []), a])
  }
  return grupos
})
const hora = computed(() => (props.linea.at ? formatClock(props.linea.at, props.ahora) : null))
</script>

<template>
  <MensajeConversacion
    :quien="linea.role === 'user' ? (linea.from && !linea.from.self ? linea.from.name || 'Otro aparato' : 'Tú') : 'Fogar'"
    :propio="linea.role === 'user'"
    :texto="linea.text"
    :adjuntos="linea.attachments?.length"
    :hora="hora"
    :push="linea.origin === 'push'"
    :escribiendo="linea.state === 'streaming'"
    :progreso="progreso"
    :aviso="aviso"
    :aviso-callado="!!pila && linea.state === 'ended' && linea.reason !== 'closed'"
    :pila="pila"
  >
    <!-- Uno quitado no llegó a OpenClaw: no hay de dónde leer sus archivos. -->
    <template v-if="linea.messageState !== 'withdrawn'" #adjuntos>
      <AdjuntosMensaje v-for="[mensaje, adjuntos] in archivos" :key="mensaje" :conversacion="linea.otherConversation ?? conversacion" :mensaje="mensaje" :adjuntos="adjuntos" />
    </template>
  </MensajeConversacion>
  <div v-if="linea.messageState === 'pending' && linea.messageId" class="acciones">
    <FgBoton v-if="primeroEnCola" tam="sm" @click="$emit('ahora')">Enviar ahora</FgBoton>
    <FgBoton tam="sm" @click="$emit('quitar', linea.messageId)">Quitar</FgBoton>
  </div>
</template>

<style scoped>
.acciones {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: -12px;
}
</style>
