<script setup lang="ts">
import FgIcono from '@/components/FgIcono.vue'
import { SECCIONES } from '@/lib/ajustes'

// Ajustes: la lista de secciones (lib/ajustes.ts); cada una abre su pantalla.
</script>

<template>
  <div class="pantalla">
    <header>
      <h1 class="fg-h1">Ajustes</h1>
      <p class="fg-sub">Lo que se configura del gateway sin ir a la terminal.</p>
    </header>
    <ul class="secciones">
      <li v-for="s in SECCIONES" :key="s.id">
        <RouterLink :to="`/ajustes/${s.id}`" class="seccion">
          <span class="texto">
            <span class="titulo">{{ s.titulo }}</span>
            <span class="fg-meta">{{ s.resumen }}</span>
          </span>
          <FgIcono nombre="derecha" />
        </RouterLink>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.pantalla {
  display: flex;
  flex-direction: column;
  gap: 28px;
  max-width: 720px;
}
header {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.secciones {
  margin: 0;
  padding: 0;
  list-style: none;
  border-radius: var(--radio-bloque);
  background: var(--piedra);
}
.secciones li + li {
  border-top: 1px solid var(--veta);
}
.seccion {
  display: flex;
  align-items: center;
  gap: 16px;
  min-height: 64px;
  padding: 14px 18px;
  color: var(--hueso-suave);
  border-radius: var(--radio-bloque);
  transition: background-color var(--t-rapido) ease;
}
.seccion:hover {
  background: rgb(236 230 220 / 0.04);
  color: var(--hueso);
}
.texto {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.titulo {
  color: var(--hueso);
  font-weight: 600;
}
</style>
