<script setup>
import { computed, onMounted, ref } from 'vue'
import { useApprovalsStore } from '../stores/approvals.js'
import EditWarnings from '../components/EditWarnings.vue'

const store = useApprovalsStore()
const open = ref({})          // event_id -> diff expanded
const bulkMessage = ref('')
const bulkBusy = ref(false)

onMounted(() => store.refresh({ withHistory: true }))

function opIcon(op) {
  if (op === 'move') return 'bi-arrow-left-right'
  if (op === 'delete') return 'bi-trash3'
  return 'bi-pencil-square'
}

function title(item) {
  if (item.op === 'move') return `Move ${item.src_path} → ${item.dst_path}`
  if (item.op === 'delete') return `Delete ${item.rel_path}`
  return `${item.is_new ? 'Create' : 'Edit'} ${item.rel_path}`
}

function diffLineClass(line) {
  if (line.startsWith('+++') || line.startsWith('---')) return 'diff-header'
  if (line.startsWith('+')) return 'diff-add'
  if (line.startsWith('-')) return 'diff-remove'
  if (line.startsWith('@@')) return 'diff-hunk'
  return 'diff-context'
}

function stats(diff) {
  let add = 0, del = 0
  for (const l of (diff || '').split('\n')) {
    if (l.startsWith('+') && !l.startsWith('+++')) add++
    else if (l.startsWith('-') && !l.startsWith('---')) del++
  }
  return { add, del }
}

const bulkCount = computed(() => store.approvableAll.length)

async function approveAll() {
  bulkBusy.value = true
  bulkMessage.value = ''
  const total = bulkCount.value
  const applied = await store.approveAll()
  bulkMessage.value = applied === total
    ? `Applied ${applied} change${applied === 1 ? '' : 's'}.`
    : `Applied ${applied} of ${total}. The rest need a look — see the notes on their cards.`
  bulkBusy.value = false
}

const STATUS = {
  applied:   { icon: 'bi-check-circle-fill', cls: 'text-success', label: 'Applied' },
  discarded: { icon: 'bi-x-circle',          cls: 'text-danger',  label: 'Discarded' },
  replaced:  { icon: 'bi-arrow-repeat',      cls: 'text-warning', label: 'Replaced by a newer proposal' },
}
</script>

<template>
  <div class="approvals">
    <div class="approvals-head">
      <h1 class="approvals-title">
        Approvals
        <span v-if="store.count" class="badge rounded-pill bg-warning text-dark ms-2">{{ store.count }}</span>
      </h1>
      <button
        v-if="bulkCount > 1"
        class="btn btn-sm btn-success"
        :disabled="bulkBusy"
        @click="approveAll"
      >
        <i class="bi bi-check2-all me-1"></i>Approve all {{ bulkCount }}
      </button>
    </div>
    <p class="approvals-sub">
      Changes an AI proposed. Nothing is saved until you approve it here.
      <span v-if="store.items.some(i => i.op === 'delete')">Deletes are never part of “Approve all”.</span>
    </p>

    <div v-if="bulkMessage" class="alert alert-secondary py-2 small">{{ bulkMessage }}</div>
    <div v-if="store.error" class="alert alert-danger py-2 small">Couldn't load: {{ store.error }}</div>

    <div v-if="store.loaded && !store.items.length" class="approvals-empty">
      <i class="bi bi-inbox"></i>
      <div>Nothing waiting for you.</div>
    </div>

    <div
      v-for="item in store.items"
      :key="item.event_id"
      class="card-approval"
      :class="{ 'card-approval--danger': item.op === 'delete', 'card-approval--warn': item.op !== 'delete' && item.warnings?.length }"
    >
      <div class="card-approval-head">
        <i :class="['bi', 'me-2', opIcon(item.op)]" :style="{ color: item.op === 'delete' ? '#f87171' : 'var(--accent)' }"></i>
        <span class="card-approval-title">{{ title(item) }}</span>
        <span v-if="item.via_connector" class="badge bg-secondary ms-auto">via connected app</span>
      </div>
      <div class="card-approval-summary">{{ item.summary }}</div>

      <EditWarnings :warnings="item.warnings || []" />

      <div v-if="store.problems[item.event_id]" class="card-approval-problem" role="alert">
        <i class="bi bi-exclamation-octagon-fill me-1"></i>{{ store.problems[item.event_id].message }}
      </div>

      <button class="card-approval-toggle" @click="open[item.event_id] = !open[item.event_id]">
        <i :class="['bi', 'me-1', open[item.event_id] ? 'bi-chevron-down' : 'bi-chevron-right']"></i>
        {{ open[item.event_id] ? 'Hide' : 'Show' }} changes
        <span class="text-success ms-2">+{{ stats(item.diff).add }}</span>
        <span class="text-danger ms-1">−{{ stats(item.diff).del }}</span>
      </button>
      <div v-if="open[item.event_id]" class="diff-viewer">
        <div v-for="(line, li) in (item.diff || '').split('\n')" :key="li" :class="['diff-line', diffLineClass(line)]">{{ line }}</div>
      </div>

      <div class="card-approval-actions">
        <button
          :class="['btn', 'btn-sm', item.op === 'delete' ? 'btn-danger' : 'btn-success']"
          :disabled="store.busy[item.event_id] || store.problems[item.event_id]?.stale"
          @click="store.approve(item.event_id)"
        >
          <i class="bi bi-check-lg me-1"></i>{{ item.op === 'delete' ? 'Confirm delete' : 'Approve' }}
        </button>
        <button
          class="btn btn-sm btn-outline-secondary"
          :disabled="store.busy[item.event_id]"
          @click="store.discard(item.event_id)"
        >
          <i class="bi bi-x-lg me-1"></i>Discard
        </button>
      </div>
    </div>

    <h2 v-if="store.history.length" class="approvals-history-title">Recently settled</h2>
    <ul v-if="store.history.length" class="approvals-history">
      <li v-for="h in store.history" :key="h.event_id">
        <template v-if="h.autosaved">
          <i class="bi bi-lightning-charge-fill me-2 text-info"></i>
          <span class="approvals-history-label">Auto-saved</span>
        </template>
        <template v-else>
          <i :class="['bi', 'me-2', STATUS[h.status].icon, STATUS[h.status].cls]"></i>
          <span class="approvals-history-label">{{ STATUS[h.status].label }}</span>
        </template>
        <code class="mx-1">{{ h.path }}</code>
        <span class="text-muted">— {{ h.summary }}</span>
        <button
          v-if="h.undoable"
          class="btn btn-sm btn-outline-secondary ms-2 py-0"
          style="font-size: 0.72rem;"
          :disabled="store.busy[h.event_id]"
          @click="store.undo(h.event_id)"
        >Undo</button>
        <div v-if="store.problems[h.event_id]" class="text-danger small mt-1">{{ store.problems[h.event_id].message }}</div>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.approvals { max-width: 52rem; margin: 0 auto; padding: 1rem; }
.approvals-head { display: flex; align-items: center; justify-content: space-between; gap: 1rem; }
.approvals-title { font-size: 1.25rem; margin: 0; display: flex; align-items: center; }
.approvals-sub { color: var(--text-muted-custom); font-size: 0.85rem; margin: 0.25rem 0 1rem; }
.approvals-empty { text-align: center; color: var(--text-muted-custom); padding: 3rem 0; }
.approvals-empty i { font-size: 2rem; display: block; margin-bottom: 0.5rem; }

.card-approval {
  background: var(--bg-card, #1e1e2e);
  border: 1px solid var(--border-color, rgba(255,255,255,0.07));
  border-radius: 10px;
  overflow: hidden;
  margin-bottom: 0.9rem;
}
.card-approval--danger { border-color: rgba(248,113,113,0.4); }
.card-approval--warn { border-color: rgba(251,191,36,0.4); }
.card-approval-head {
  display: flex; align-items: center; padding: 0.6rem 0.85rem;
  border-bottom: 1px solid var(--border-color, rgba(255,255,255,0.07));
  background: rgba(110, 168, 254, 0.05);
}
.card-approval-title { font-size: 0.85rem; word-break: break-all; }
.card-approval-summary {
  padding: 0.5rem 0.85rem; font-size: 0.82rem; color: var(--text-muted-custom);
  border-bottom: 1px solid var(--border-color, rgba(255,255,255,0.07));
}
.card-approval-problem {
  padding: 0.55rem 0.85rem; font-size: 0.8rem; color: #f87171;
  background: rgba(248,113,113,0.08); border-bottom: 1px solid rgba(248,113,113,0.25);
}
.card-approval-toggle {
  display: block; width: 100%; text-align: left; background: none; border: 0;
  padding: 0.5rem 0.85rem; font-size: 0.78rem; color: var(--text-muted-custom); cursor: pointer;
}
.card-approval-actions {
  display: flex; gap: 0.5rem; padding: 0.6rem 0.85rem;
  border-top: 1px solid var(--border-color, rgba(255,255,255,0.07));
}

.diff-viewer { max-height: 320px; overflow: auto; font-family: monospace; font-size: 0.76rem; background: var(--bg-app, #13131f); }
.diff-line { display: block; padding: 0 0.75rem; white-space: pre; line-height: 1.5; }
.diff-add    { background: rgba(117,183,152,0.13); color: #75b798; }
.diff-remove { background: rgba(248,113,113,0.13); color: #f87171; }
.diff-hunk   { color: #6ea8fe; opacity: 0.75; }
.diff-header { color: var(--text-muted-custom); opacity: 0.6; }
.diff-context{ color: var(--text-muted-custom); }

.approvals-history-title { font-size: 0.95rem; margin: 1.5rem 0 0.5rem; color: var(--text-muted-custom); }
.approvals-history { list-style: none; padding: 0; margin: 0; font-size: 0.8rem; }
.approvals-history li { padding: 0.3rem 0; border-bottom: 1px solid var(--border-color, rgba(255,255,255,0.05)); word-break: break-word; }
.approvals-history-label { font-weight: 600; }
</style>
