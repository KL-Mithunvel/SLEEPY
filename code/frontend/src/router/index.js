import { createRouter, createWebHistory } from 'vue-router'
import TodayView from '../views/TodayView.vue'

const routes = [
  { path: '/',         redirect: '/today' },
  { path: '/today',    component: TodayView,                                              meta: { title: 'Today',     perm: 'logs:read'    } },
  { path: '/projects', component: () => import('../views/ProjectsView.vue'),              meta: { title: 'Projects',  perm: 'projects:read' } },
  { path: '/logs',     component: () => import('../views/LogsView.vue'),                  meta: { title: 'Logs',      perm: 'logs:read'    } },
  { path: '/ai',             component: () => import('../views/AiView.vue'),             meta: { title: 'Assistant',    perm: 'ai:suggest'        } },
  { path: '/approvals',      component: () => import('../views/ApprovalsView.vue'),      meta: { title: 'Approvals',    perm: 'ai:edit_md'         } },
  { path: '/integrations',   component: () => import('../views/IntegrationsView.vue'),   meta: { title: 'Integrations', perm: 'integrations:send'  } },
  { path: '/admin',          component: () => import('../views/AdminView.vue'),          meta: { title: 'Admin',        perm: 'admin:security'     } },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  document.title = `${to.meta.title || 'SLEEPY'} — SLEEPY`
})

export default router
