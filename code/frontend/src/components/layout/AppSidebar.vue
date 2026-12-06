<script setup>
import { onMounted, onBeforeUnmount } from 'vue'
import { RouterLink, useLink } from 'vue-router'
import { useAuthStore } from '../../stores/auth.js'
import { useApprovalsStore } from '../../stores/approvals.js'

const auth = useAuthStore()
const approvals = useApprovalsStore()

// Keep the Approvals badge honest: on load, every minute, and whenever the tab regains focus.
let timer = null
const refreshBadge = () => { if (auth.user?.permissions?.includes('ai:edit_md')) approvals.refresh() }
const onVisible = () => { if (document.visibilityState === 'visible') refreshBadge() }
onMounted(() => {
  refreshBadge()
  timer = setInterval(refreshBadge, 60000)
  document.addEventListener('visibilitychange', onVisible)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  document.removeEventListener('visibilitychange', onVisible)
})

const navItems = [
  { to: '/today',    label: 'Today',     icon: 'bi-calendar-check', perm: 'logs:read'    },
  { to: '/projects', label: 'Projects',  icon: 'bi-folder2-open',   perm: 'projects:read' },
  { to: '/logs',     label: 'Logs',      icon: 'bi-journal-text',   perm: 'logs:read'    },
  { to: '/ai',             label: 'Assistant',    icon: 'bi-stars',            perm: 'ai:suggest'        },
  { to: '/approvals',       label: 'Approvals',    icon: 'bi-patch-check',      perm: 'ai:edit_md', badge: true },
  { to: '/integrations',   label: 'Integrations', icon: 'bi-plug-fill',        perm: 'integrations:send' },
  { to: '/admin',          label: 'Admin',        icon: 'bi-shield-lock',      perm: 'admin:security'    },
]

function canSee(perm) {
  if (!auth.user) return false
  return auth.user.permissions.includes(perm)
}
</script>

<template>
  <aside class="app-sidebar">
    <div class="sidebar-brand">
      <div class="brand-name">SLEEPY</div>
      <div class="brand-sub">Even when sleeping,<br>work is tracked.</div>
    </div>

    <nav class="sidebar-nav">
      <ul class="nav flex-column">
        <li v-for="item in navItems" :key="item.to" class="nav-item">
          <RouterLink
            v-if="canSee(item.perm)"
            :to="item.to"
            class="nav-link"
            active-class="active"
          >
            <i :class="item.icon"></i>
            <span>{{ item.label }}</span>
            <span v-if="item.badge && approvals.count" class="nav-badge" :aria-label="`${approvals.count} waiting`">{{ approvals.count }}</span>
          </RouterLink>
        </li>
      </ul>
    </nav>

    <div class="sidebar-footer px-3 py-3" style="border-top: 1px solid var(--border-subtle);">
      <div class="d-flex align-items-center gap-2">
        <i class="bi bi-person-circle" style="font-size: 1.1rem; color: var(--text-muted-custom);"></i>
        <div style="font-size: 0.75rem; color: var(--text-muted-custom); line-height: 1.3; overflow: hidden;">
          <div class="text-truncate fw-medium" style="color: #ced4da;">{{ auth.user?.name }}</div>
          <div class="text-truncate">{{ auth.user?.email }}</div>
        </div>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.nav-badge {
  margin-left: auto;
  min-width: 1.25rem;
  padding: 0 0.35rem;
  border-radius: 999px;
  background: #fbbf24;
  color: #1a1a1a;
  font-size: 0.7rem;
  font-weight: 700;
  line-height: 1.25rem;
  text-align: center;
}
@media (max-width: 1024px) {
  .nav-badge { position: absolute; top: 2px; right: 22%; margin: 0; }
  .nav-link { position: relative; }
}
</style>
