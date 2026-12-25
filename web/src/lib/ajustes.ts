import type { Component } from 'vue'

// Las secciones de Ajustes: una sección nueva es una entrada más. Cada una vive en /ajustes/<id>
// (el router saca sus rutas de aquí) y, como todo Ajustes, es de quien cuida del hogar (`manage`).
export interface SeccionAjustes {
  id: string
  titulo: string
  /** Una línea: qué se ajusta ahí. */
  resumen: string
  vista: () => Promise<Component>
}

export const SECCIONES: SeccionAjustes[] = [
  {
    id: 'orquestador',
    titulo: 'Orquestador',
    resumen: 'La conexión con OpenClaw y el plugin Fogar: qué versión tienes y cómo actualizarla.',
    vista: () => import('@/views/OrquestadorView.vue'),
  },
  {
    id: 'voice',
    titulo: 'Voz',
    resumen: 'De dónde sale la transcripción y la voz de Fogar: servicio, dirección y claves.',
    vista: () => import('@/views/VozView.vue'),
  },
  {
    id: 'hora',
    titulo: 'Hora',
    resumen: 'La zona horaria de la casa, para los recordatorios y el día de las conversaciones.',
    vista: () => import('@/views/HoraView.vue'),
  },
]
