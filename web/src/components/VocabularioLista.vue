<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import {
  addRule,
  addTerm,
  deleteRule,
  deleteTerm,
  listRules,
  listTerms,
  type VocabularyOwner,
  type VocabularyRule,
  type VocabularySource,
  type VocabularyTerm,
} from '@/api/vocabulary'
import { ApiError } from '@/api/http'
import FgBoton from '@/components/FgBoton.vue'
import FgCampo from '@/components/FgCampo.vue'
import { RULE_MAX_BYTES, TERM_MAX_BYTES, readProblem, textProblem, writeProblem } from '@/lib/vocabulary'
import { toast } from '@/lib/toasts'

// The words and rules of one owner (the person's or the household's): the list, delete, and add a
// manual one. What Fogar learned from corrections shows here too, marked «Aprendida»; the person
// can delete it. The texts are personal data: they are only rendered, never logged or stored.
const props = defineProps<{ owner: VocabularyOwner; titulo: string; nota?: string }>()

const terms = shallowRef<VocabularyTerm[]>([])
const rules = shallowRef<VocabularyRule[]>([])
const loaded = ref(false)
const error = ref<string | null>(null)
const busy = ref<string | null>(null)

async function cargar(): Promise<void> {
  try {
    const [t, r] = await Promise.all([listTerms(props.owner), listRules(props.owner)])
    terms.value = t
    rules.value = r
    error.value = null
  } catch (e) {
    // Only «lo mío» has the person-less case; the household's list keeps the generic text.
    error.value = (props.owner.kind === 'me' ? readProblem(e) : null) ?? 'No pude leer este vocabulario.'
  } finally {
    loaded.value = true
  }
}
onMounted(cargar)

const origen = (s: VocabularySource): string => (s === 'learned' ? 'Aprendida' : 'Manual')

// Add a term.
const nuevoTermino = ref('')
const errorTermino = ref<string | null>(null)
async function anadirTermino(): Promise<void> {
  const problema = textProblem(nuevoTermino.value, TERM_MAX_BYTES)
  errorTermino.value = problema
  if (problema || busy.value) return
  busy.value = 'term+'
  try {
    await addTerm(props.owner, nuevoTermino.value.normalize('NFC').trim())
    nuevoTermino.value = ''
    await cargar()
  } catch (e) {
    const dicho = writeProblem(e)
    if (dicho) errorTermino.value = dicho
    else toast('bad', 'No he podido añadirla', 'Prueba otra vez.')
  } finally {
    busy.value = null
  }
}

// Add a rule.
const origenRegla = ref('')
const destinoRegla = ref('')
const errorOrigen = ref<string | null>(null)
const errorDestino = ref<string | null>(null)
async function anadirRegla(): Promise<void> {
  errorOrigen.value = textProblem(origenRegla.value, RULE_MAX_BYTES)
  errorDestino.value = textProblem(destinoRegla.value, RULE_MAX_BYTES)
  if (errorOrigen.value || errorDestino.value || busy.value) return
  busy.value = 'rule+'
  try {
    await addRule(props.owner, origenRegla.value.normalize('NFC').trim(), destinoRegla.value.normalize('NFC').trim())
    origenRegla.value = ''
    destinoRegla.value = ''
    await cargar()
  } catch (e) {
    const dicho = writeProblem(e)
    if (dicho) errorDestino.value = dicho
    else toast('bad', 'No he podido añadirla', 'Prueba otra vez.')
  } finally {
    busy.value = null
  }
}

async function borrar(kind: 'term' | 'rule', id: number): Promise<void> {
  if (busy.value) return
  busy.value = `${kind}${id}`
  try {
    await (kind === 'term' ? deleteTerm(props.owner, id) : deleteRule(props.owner, id))
    await cargar()
  } catch (e) {
    // 404: already gone (deleted elsewhere); the list is refreshed either way.
    if (!(e instanceof ApiError && e.kind === 'not-found')) toast('bad', 'No he podido borrarla', 'Sigue ahí. Prueba otra vez.')
    await cargar()
  } finally {
    busy.value = null
  }
}

const vacio = computed(() => loaded.value && !error.value && !terms.value.length && !rules.value.length)
</script>

<template>
  <section class="vocabulario" :aria-label="titulo">
    <header>
      <h2 class="fg-h2">{{ titulo }}</h2>
      <p v-if="nota" class="fg-sub">{{ nota }}</p>
    </header>
    <p v-if="error" class="fg-meta" role="alert">{{ error }}</p>
    <template v-else>
      <p v-if="vacio" class="fg-meta">Todavía no hay nada.</p>

      <div class="bloque">
        <h3>Palabras</h3>
        <p class="fg-meta">Nombres y términos que Fogar debe esperar al transcribir.</p>
        <ul v-if="terms.length" class="filas" aria-label="Palabras">
          <li v-for="t in terms" :key="t.id">
            <span class="texto">{{ t.term }}</span>
            <span class="origen fg-tenue">{{ origen(t.source) }}</span>
            <FgBoton tam="sm" :ocupado="busy === `term${t.id}`" :aria-label="`Borrar la palabra ${t.term}`" @click="borrar('term', t.id)">
              Borrar
            </FgBoton>
          </li>
        </ul>
        <form class="alta" novalidate @submit.prevent="anadirTermino">
          <FgCampo v-model="nuevoTermino" etiqueta="Palabra nueva" :error="errorTermino" autocomplete="off" />
          <FgBoton type="submit" variante="principal" :ocupado="busy === 'term+'">Añadir</FgBoton>
        </form>
      </div>

      <div class="bloque">
        <h3>Reglas</h3>
        <p class="fg-meta">Lo que Fogar oye mal siempre y cómo debe escribirse. Se aplica a palabras enteras.</p>
        <ul v-if="rules.length" class="filas" aria-label="Reglas">
          <li v-for="r in rules" :key="r.id">
            <span class="texto">{{ r.from }} → {{ r.to }}</span>
            <span class="origen fg-tenue">{{ origen(r.source) }}</span>
            <FgBoton tam="sm" :ocupado="busy === `rule${r.id}`" :aria-label="`Borrar la regla ${r.from} → ${r.to}`" @click="borrar('rule', r.id)">
              Borrar
            </FgBoton>
          </li>
        </ul>
        <form class="alta" novalidate @submit.prevent="anadirRegla">
          <FgCampo v-model="origenRegla" etiqueta="Lo que oigo" :error="errorOrigen" autocomplete="off" />
          <FgCampo v-model="destinoRegla" etiqueta="Cómo se escribe" :error="errorDestino" autocomplete="off" />
          <FgBoton type="submit" variante="principal" :ocupado="busy === 'rule+'">Añadir</FgBoton>
        </form>
      </div>
    </template>
  </section>
</template>

<style scoped>
.vocabulario {
  display: flex;
  flex-direction: column;
  gap: 20px;
}
header,
.bloque {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.bloque {
  gap: 12px;
}
.bloque h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
.filas {
  margin: 0;
  padding: 0;
  list-style: none;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.filas li {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 52px;
  padding: 8px 16px;
}
.filas li + li {
  border-top: 1px solid var(--veta);
}
.texto {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}
.origen {
  font-size: 13px;
}
.alta {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 12px;
}
.alta :deep(.campo) {
  flex: 1 1 200px;
}
.alta > button {
  margin-top: 30px;
}
</style>
