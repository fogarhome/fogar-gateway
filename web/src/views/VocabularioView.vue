<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { getMe } from '@/api/admin'
import VocabularioLista from '@/components/VocabularioLista.vue'
import { useSessionStore } from '@/stores/session'

// «Mi vocabulario»: las palabras y reglas que Fogar usa al transcribir lo que dictas tú. Quien cuida
// del hogar (`settings`) ve debajo también las del hogar, que usan los aparatos compartidos. Solo se
// aplican con el transcriptor de Fogar; con ElevenLabs no se envían.
const session = useSessionStore()
const casa = ref<string | null>(null)

onMounted(async () => {
  if (!session.can('settings')) return
  try {
    casa.value = (await getMe()).home?.id ?? null
  } catch {
    casa.value = null // sin el hogar solo se enseña lo mío
  }
})
</script>

<template>
  <div class="pantalla">
    <header>
      <h1 class="fg-h1">Mi vocabulario</h1>
      <p class="fg-sub">
        Nombres y términos que Fogar debe entender bien cuando dictas. Lo que escribes tú es tuyo: nadie más lo ve. También
        aprende de tus correcciones, y lo aprendido puedes borrarlo aquí.
      </p>
    </header>
    <VocabularioLista :owner="{ kind: 'me' }" titulo="Lo mío" />
    <VocabularioLista
      v-if="casa"
      :owner="{ kind: 'home', id: casa }"
      titulo="Del hogar"
      nota="Lo usan los aparatos del hogar y se suma a lo de cada persona."
    />
  </div>
</template>

<style scoped>
.pantalla {
  display: flex;
  flex-direction: column;
  gap: 32px;
  max-width: 720px;
}
header {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
</style>
