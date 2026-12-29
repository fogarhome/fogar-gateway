<script setup lang="ts">
// Iconos de interfaz: SVG lineales de trazo 1,75 redondeado en currentColor (fogar-brand: «propuesto»).
// Decorativos: el texto de al lado o el aria-label del botón dice qué son.
export type IconoNombre = 'estado' | 'sesiones' | 'clientes' | 'menu' | 'mas' | 'buscar' | 'izquierda' | 'derecha' | 'cerrar' | 'copiar' | 'conversaciones' | 'enviar' | 'parar' | 'personas' | 'agentes' | 'dispositivos' | 'vocabulario' | 'casa' | 'ajustes' | 'pr' | 'pr-borrador' | 'pr-fusionada' | 'pr-cerrada' | 'issue' | 'issue-cerrada' | 'puntos' | 'archivar' | 'desarchivar' | 'eliminar' | 'clip' | 'hoja'

defineProps<{ nombre: IconoNombre; tam?: number }>()
</script>

<template>
  <svg
    :width="tam ?? 18"
    :height="tam ?? 18"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.75"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <template v-if="nombre === 'estado'">
      <circle cx="5" cy="12" r="2.5" /><circle cx="19" cy="6" r="2.5" /><circle cx="19" cy="18" r="2.5" />
      <path d="M7.5 12h4l5-5M11.5 12l5 5" />
    </template>
    <path v-else-if="nombre === 'sesiones'" d="M4 6h16M4 12h16M4 18h10" />
    <template v-else-if="nombre === 'clientes'"><rect x="4" y="3" width="16" height="12" rx="2" /><path d="M8 21h8M12 15v6" /></template>
    <path v-else-if="nombre === 'menu'" d="M4 7h16M4 12h16M4 17h16" />
    <path v-else-if="nombre === 'mas'" d="M12 5v14M5 12h14" />
    <template v-else-if="nombre === 'buscar'"><circle cx="11" cy="11" r="6" /><path d="M20 20l-4.2-4.2" /></template>
    <path v-else-if="nombre === 'izquierda'" d="M15 6l-6 6 6 6" />
    <path v-else-if="nombre === 'derecha'" d="M9 6l6 6-6 6" />
    <path v-else-if="nombre === 'cerrar'" d="M6 6l12 12M18 6L6 18" />
    <template v-else-if="nombre === 'copiar'"><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3" /></template>
    <path v-else-if="nombre === 'conversaciones'" d="M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-8l-4 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z" />
    <path v-else-if="nombre === 'enviar'" d="M12 19V5M6 11l6-6 6 6" />
    <rect v-else-if="nombre === 'parar'" x="7" y="7" width="10" height="10" rx="2" />
    <template v-else-if="nombre === 'personas'"><circle cx="9" cy="8" r="3.5" /><path d="M2.5 20c.6-3.6 3.2-6 6.5-6s5.9 2.4 6.5 6M16 4.6a3.5 3.5 0 0 1 0 6.8M18.5 14.4c1.7.9 2.8 2.9 3 5.6" /></template>
    <template v-else-if="nombre === 'agentes'"><rect x="4" y="8" width="16" height="11" rx="3" /><path d="M12 8V4.5M9 13v1.5M15 13v1.5" /></template>
    <template v-else-if="nombre === 'casa'"><path d="M4 11l8-7 8 7" /><path d="M6 9.5V20h12V9.5M10 20v-5h4v5" /></template>
    <template v-else-if="nombre === 'ajustes'"><path d="M4 7h9M17 7h3M4 17h3M11 17h9" /><circle cx="15" cy="7" r="2" /><circle cx="9" cy="17" r="2" /></template>
    <template v-else-if="nombre === 'pr'"><circle cx="6" cy="6" r="2.5" /><circle cx="6" cy="18" r="2.5" /><circle cx="18" cy="18" r="2.5" /><path d="M6 8.5v7M18 15.5V9a3 3 0 0 0-3-3h-4M13 3.5L10.5 6 13 8.5" /></template>
    <template v-else-if="nombre === 'pr-borrador'"><circle cx="6" cy="6" r="2.5" /><circle cx="6" cy="18" r="2.5" /><circle cx="18" cy="18" r="2.5" /><path d="M6 8.5v7M18 12.5v3M18 6v1.5" /></template>
    <template v-else-if="nombre === 'pr-fusionada'"><circle cx="6" cy="6" r="2.5" /><circle cx="6" cy="18" r="2.5" /><circle cx="18" cy="14" r="2.5" /><path d="M6 8.5v7M6 8.5c0 3 2.5 5.5 9.5 5.5" /></template>
    <template v-else-if="nombre === 'pr-cerrada'"><circle cx="6" cy="6" r="2.5" /><circle cx="6" cy="18" r="2.5" /><circle cx="18" cy="18" r="2.5" /><path d="M6 8.5v7M18 15.5V11M15.5 4.5l5 5M20.5 4.5l-5 5" /></template>
    <template v-else-if="nombre === 'issue'"><circle cx="12" cy="12" r="8" /><circle cx="12" cy="12" r="1.5" /></template>
    <template v-else-if="nombre === 'issue-cerrada'"><circle cx="12" cy="12" r="8" /><path d="M8.5 12.2l2.4 2.4 4.6-5" /></template>
    <template v-else-if="nombre === 'vocabulario'"><path d="M5 4.5h10a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3V4.5z" /><path d="M9 9h5M9 12.5h5" /></template>
    <path v-else-if="nombre === 'puntos'" d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3" />
    <template v-else-if="nombre === 'archivar'"><rect x="3.5" y="4.5" width="17" height="4.5" rx="1.5" /><path d="M5.5 9v9A1.5 1.5 0 0 0 7 19.5h10a1.5 1.5 0 0 0 1.5-1.5V9M10 13h4" /></template>
    <path v-else-if="nombre === 'desarchivar'" d="M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4M12 15V4M8 8l4-4 4 4" />
    <path v-else-if="nombre === 'eliminar'" d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 12.5h9l1-12.5M10.5 11v5M13.5 11v5" />
    <path v-else-if="nombre === 'clip'" d="M19.5 11.5l-7.6 7.6a4.8 4.8 0 0 1-6.8-6.8l8-8a3.2 3.2 0 0 1 4.5 4.5l-7.9 7.9a1.6 1.6 0 0 1-2.3-2.3l7-7" />
    <path v-else-if="nombre === 'hoja'" d="M7 3.5h7l4 4v13H7zM14 3.5v4h4M10 12h5M10 15.5h5" />
    <template v-else-if="nombre === 'dispositivos'"><rect x="7" y="2.5" width="10" height="19" rx="2" /><path d="M11 18.5h2" /></template>
  </svg>
</template>
