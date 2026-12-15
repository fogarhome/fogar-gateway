<script setup lang="ts">
import { useId } from 'vue'
import FgBoton from './FgBoton.vue'
import FgCampo from './FgCampo.vue'

// A secret the gateway never sends back: it only says whether one is saved. «Cambiar» opens an empty
// password field; what is typed goes up through `v-model` and the parent empties it after sending.
// An empty field means «keep the saved one». Nothing here ever shows a value other than the dots.
const valor = defineModel<string>({ default: '' })
const editando = defineModel<boolean>('editando', { default: false })
const props = defineProps<{
  etiqueta: string
  guardada: boolean
  disabled?: boolean
  /** Why it is disabled, under the field. */
  motivo?: string
}>()
const id = useId()

function cancelar(): void {
  valor.value = ''
  editando.value = false
}
</script>

<template>
  <div class="secreto">
    <template v-if="editando && !props.disabled">
      <FgCampo v-model="valor" :etiqueta="`${etiqueta} nueva`" type="password" autocomplete="new-password" pista="Déjala vacía para conservar la guardada." />
      <FgBoton tam="sm" @click="cancelar">Cancelar</FgBoton>
    </template>
    <template v-else>
      <span class="nombre">{{ etiqueta }}: <span class="estado" data-testid="secreto-estado">{{ guardada ? 'guardada' : 'vacía' }}</span></span>
      <FgBoton tam="sm" :disabled="props.disabled" :aria-label="`Cambiar ${etiqueta}`" :aria-describedby="motivo ? `${id}-m` : undefined" @click="editando = true">Cambiar</FgBoton>
    </template>
    <p v-if="motivo && props.disabled" :id="`${id}-m`" class="nota">{{ motivo }}</p>
  </div>
</template>

<style scoped>
.secreto {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 8px 12px;
}
.nombre {
  font-size: 14px;
  font-weight: 550;
}
.estado {
  color: var(--hueso-tenue);
  font-weight: 400;
}
.nota {
  flex: 1 1 100%;
  margin: 0;
  font-size: 13px;
  color: var(--hueso-tenue);
}
</style>
