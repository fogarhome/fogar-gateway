import { createRouter, createWebHistory } from 'vue-router'
import { SECCIONES } from './lib/ajustes'
import { type Permission, useSessionStore } from './stores/session'

declare module 'vue-router' {
  interface RouteMeta {
    permiso?: Permission
    public?: boolean
  }
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'estado', component: () => import('./views/EstadoView.vue'), meta: { permiso: 'status' } },
    { path: '/conversaciones', name: 'conversaciones', component: () => import('./views/ConversacionesView.vue'), meta: { permiso: 'chat' } },
    { path: '/conversaciones/:id', name: 'conversacion', component: () => import('./views/ConversacionView.vue'), meta: { permiso: 'chat' } },
    { path: '/casa', name: 'casa', component: () => import('./views/CasaView.vue'), meta: { permiso: 'house.view' } },
    { path: '/sesiones/:id?', name: 'sesiones', component: () => import('./views/SesionesView.vue'), meta: { permiso: 'status' } },
    { path: '/clientes', name: 'clientes', component: () => import('./views/ClientesView.vue'), meta: { permiso: 'devices' } },
    { path: '/clientes/:id', name: 'cliente', component: () => import('./views/ClienteView.vue'), meta: { permiso: 'devices' } },
    { path: '/personas', name: 'personas', component: () => import('./views/PersonasView.vue'), meta: { permiso: 'people' } },
    { path: '/agentes', name: 'agentes', component: () => import('./views/AgentesView.vue'), meta: { permiso: 'agents' } },
    { path: '/dispositivos', name: 'dispositivos', component: () => import('./views/DispositivosView.vue') },
    // Mi vocabulario: lo de cada persona (basta con poder hablar); lo del hogar lo muestra solo a quien cuida de él.
    { path: '/vocabulario', name: 'vocabulario', component: () => import('./views/VocabularioView.vue'), meta: { permiso: 'chat' } },
    { path: '/ajustes', name: 'ajustes', component: () => import('./views/AjustesView.vue'), meta: { permiso: 'settings' } },
    ...SECCIONES.map((s) => ({ path: `/ajustes/${s.id}`, name: `ajustes-${s.id}`, component: s.vista, meta: { permiso: 'settings' as const } })),
    {
      path: '/conectar',
      name: 'conectar',
      component: () => import('./views/ConectarView.vue'),
      meta: { public: true },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

// Sin sesión no hay nada que enseñar: todo pasa por Conectar. Cada pantalla pide su permiso; sin él se
// va a la primera que sí. (El gateway es quien manda: esto solo evita enseñar pantallas que darían 403.)
router.beforeEach((to) => {
  const session = useSessionStore()
  if (!to.meta.public && !session.token) return { name: 'conectar' }
  if (to.name === 'conectar' && session.token) return session.inicio
  if (to.meta.permiso && !session.can(to.meta.permiso)) return session.inicio
  return true
})
