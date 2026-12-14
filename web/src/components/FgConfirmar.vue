<script setup lang="ts">
import { onBeforeUnmount, onMounted, useTemplateRef } from 'vue'
import FgBoton from './FgBoton.vue'

// Confirmación modal de algo que corta o apaga: se monta con `v-if` al preguntar. El foco entra en
// «Cancelar» (un Intro de más no confirma nada), Escape cancela, el Tab da la vuelta entre sus botones
// y, al cerrar, el foco vuelve a donde estaba.
defineProps<{ titulo: string; aceptar: string }>()
const emit = defineEmits<{ aceptar: []; cancelar: [] }>()

const dialogo = useTemplateRef<HTMLElement>('dialogo')
const botonCancelar = useTemplateRef<HTMLElement>('botonCancelar')
const antes = document.activeElement instanceof HTMLElement ? document.activeElement : null

function alTeclear(e: KeyboardEvent): void {
  if (e.key === 'Escape') return emit('cancelar')
  if (e.key !== 'Tab' || !dialogo.value) return
  const botones = [...dialogo.value.querySelectorAll<HTMLElement>('button:not([disabled])')]
  if (!botones.length) return
  const i = botones.indexOf(document.activeElement as HTMLElement)
  if (e.shiftKey ? i <= 0 : i === -1 || i === botones.length - 1) {
    e.preventDefault()
    botones[e.shiftKey ? botones.length - 1 : 0]!.focus()
  }
}
onMounted(() => {
  document.addEventListener('keydown', alTeclear)
  botonCancelar.value?.focus()
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', alTeclear)
  antes?.focus()
})
</script>

<template>
  <div class="telon" @click.self="emit('cancelar')">
    <div ref="dialogo" class="dialogo" role="alertdialog" aria-modal="true" aria-labelledby="h-confirmar" aria-describedby="p-confirmar">
      <h2 id="h-confirmar" class="fg-h2">{{ titulo }}</h2>
      <p id="p-confirmar" class="fg-suave"><slot /></p>
      <div class="dialogo-botones">
        <button ref="botonCancelar" type="button" class="cancelar" @click="emit('cancelar')">Cancelar</button>
        <FgBoton variante="principal" data-testid="aceptar" @click="emit('aceptar')">{{ aceptar }}</FgBoton>
      </div>
    </div>
  </div>
</template>

<style scoped>
.telon {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgb(0 0 0 / 0.6);
}
.dialogo {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: min(460px, 100%);
  padding: 24px;
  border-radius: var(--radio-vidrio);
  background: var(--piedra-alta);
  box-shadow: var(--sombra-vidrio);
}
.dialogo h2,
.dialogo p {
  margin: 0;
}
.dialogo-botones {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 8px;
}
.cancelar {
  height: 44px;
  padding: 0 20px;
  border: 0;
  border-radius: var(--radio-pildora);
  background: var(--velo);
  color: var(--hueso);
  font-weight: 550;
  cursor: pointer;
}
.cancelar:hover {
  background: var(--velo-alto);
}
</style>
