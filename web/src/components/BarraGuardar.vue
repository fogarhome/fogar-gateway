<script setup lang="ts">
import FgBoton from './FgBoton.vue'

// Lo que se va a guardar, dicho antes de guardarlo.
defineProps<{ aceptar: string; ocupado: boolean; falta?: boolean }>()
defineEmits<{ guardar: []; descartar: [] }>()
</script>

<template>
  <div class="guardar">
    <p role="status"><slot /></p>
    <div class="botones">
      <FgBoton tam="sm" :disabled="ocupado" @click="$emit('descartar')">Descartar</FgBoton>
      <FgBoton tam="sm" variante="principal" :ocupado="ocupado" :disabled="falta" @click="$emit('guardar')">{{ aceptar }}</FgBoton>
    </div>
  </div>
</template>

<style scoped>
.guardar {
  position: sticky;
  bottom: 16px;
  z-index: 2;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 24px;
  padding: 16px 18px;
  border-radius: var(--radio-vidrio);
  background: var(--piedra-alta);
  box-shadow: var(--sombra-vidrio);
  animation: entra var(--t-rapido) var(--ease-out);
}
@keyframes entra {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
}
p {
  margin: 0;
  flex: 1 1 260px;
  overflow-wrap: anywhere;
  font-size: 14px;
}
.botones {
  display: flex;
  gap: 10px;
}
/* Por encima de la barra de abajo del móvil. */
@media (max-width: 760px) {
  .guardar {
    bottom: 84px;
  }
}
</style>
