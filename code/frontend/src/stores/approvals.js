import { defineStore } from 'pinia'
import { apiGet, apiPost } from '../api.js'

// Changes waiting for the user's decision (chiefly ones a connected AI app staged) plus a short
// history of what was recently applied / discarded / replaced. Drives the Approvals tab and the
// sidebar badge. Nothing here can apply anything the user hasn't clicked.
export const useApprovalsStore = defineStore('approvals', {
  state: () => ({
    items: [],       // pending cards, newest first (server order)
    history: [],
    loaded: false,
    loading: false,
    error: null,
    busy: {},        // event_id -> true while a request is in flight
    problems: {},    // event_id -> { message, stale } after a failed apply
  }),

  getters: {
    count: (s) => s.items.length,
    // "Approve all" never includes deletes: those are confirmed one at a time.
    approvableAll: (s) => s.items.filter(i => i.op !== 'delete'),
  },

  actions: {
    async refresh({ withHistory = false } = {}) {
      this.loading = true
      try {
        const { pending } = await apiGet('/api/ai/pending')
        this.items = pending || []
        const live = new Set(this.items.map(i => i.event_id))
        for (const id of Object.keys(this.problems)) {
          if (!live.has(Number(id))) delete this.problems[id]
        }
        if (withHistory) {
          const { history } = await apiGet('/api/ai/approvals/history')
          this.history = history || []
        }
        this.error = null
        this.loaded = true
      } catch (e) {
        this.error = e.message
      } finally {
        this.loading = false
      }
    },

    async approve(eventId) {
      if (this.busy[eventId]) return false
      this.busy[eventId] = true
      try {
        await apiPost(`/api/ai/edit/${eventId}/confirm`, {})
        delete this.problems[eventId]
        await this.refresh({ withHistory: true })
        return true
      } catch (e) {
        // 409 = the file changed after it was proposed; the card stays so it can be discarded.
        this.problems[eventId] = { message: e.message, stale: e.status === 409 }
        return false
      } finally {
        delete this.busy[eventId]
      }
    },

    async discard(eventId) {
      if (this.busy[eventId]) return
      this.busy[eventId] = true
      try {
        await apiPost(`/api/ai/edit/${eventId}/reject`, {})
        delete this.problems[eventId]
        await this.refresh({ withHistory: true })
      } catch (e) {
        this.problems[eventId] = { message: e.message, stale: false }
      } finally {
        delete this.busy[eventId]
      }
    },

    // Take an auto-saved new file back out. Only offered while it is still exactly as saved.
    async undo(eventId) {
      if (this.busy[eventId]) return
      this.busy[eventId] = true
      try {
        await apiPost(`/api/ai/approvals/${eventId}/undo`, {})
        delete this.problems[eventId]
      } catch (e) {
        this.problems[eventId] = { message: e.message, stale: e.status === 409 }
      } finally {
        delete this.busy[eventId]
        await this.refresh({ withHistory: true })
      }
    },

    // Oldest first, so a later card never lands before the earlier one it was built on.
    async approveAll() {
      const queue = [...this.approvableAll].sort((a, b) => a.event_id - b.event_id)
      let applied = 0
      for (const item of queue) {
        if (await this.approve(item.event_id)) applied += 1
      }
      return applied
    },
  },
})
