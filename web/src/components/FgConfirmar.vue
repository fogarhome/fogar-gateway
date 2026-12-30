<script setup lang="ts">
import { onBeforeUnmount, onMounted, useId, useTemplateRef } from 'vue'
import FgBoton from './FgBoton.vue'

// Modal confirmation of something that cuts or turns off: mounted with `v-if` when asking. Focus
// enters on «Cancelar» (a stray Enter confirms nothing), Escape cancels, Tab cycles between its
// buttons and, on closing, focus returns to where it was.
defineProps<{ titulo: string; aceptar: string }>()
const emit = defineEmits<{ aceptar: []; cancelar: [] }>()
const id = useId()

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
    <div ref="dialogo" class="dialogo" role="alertdialog" aria-modal="true" :aria-labelledby="`${id}-h`" :aria-describedby="`${id}-p`">
      <h2 :id="`${id}-h`" class="fg-h2">{{ titulo }}</h2>
      <div :id="`${id}-p`" class="cuerpo fg-suave"><slot /></div>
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
  overflow-y: auto; /* en una pantalla baja, los botones siempre se alcanzan */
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
.dialogo h2 {
  margin: 0;
}
.cuerpo {
  display: flex;
  flex-direction: column;
  gap: 10px;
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
