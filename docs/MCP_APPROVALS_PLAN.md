# Approvals — a better review experience for connector changes

**Status 2026-12-06: phases 1-4 built (commits dcec913, bece8c2, dd0bf5d + this one); deploy pending the user's go-ahead.**
Built as planned, with two refinements: `target_date` (like `news_topics`) also forces review because it starts a nightly LLM plan; and auto-save refuses control characters in paths.

*(planned 2026-12-06 after the user hit two staged proposals where approving one left the other undeliverable)*

## Problem
1. **Version conflict.** Every staged edit stores a hash of the file as it was proposed (`md_editor.apply_edit`, `base_hash`).
   Applying a second proposal to the same file (or any file a nightly job/toggle touched meanwhile) fails with `EditConflict`.
   The card's only way out is Discard + ask again.
2. **Hidden.** Pending cards only appear inside the AI chat view.
3. **Always manual.** Even a brand-new file needs a tap in the web UI.

## Decisions (user, 2026-12-06)
- Apply path: **Approvals tab + opt-in safe auto-save.**
- Same-file conflicts: **newest proposal replaces the older pending one.**

## Phases — one commit each, tests green + live check before the next

1. **One pending proposal per file.** Staging a proposal for a path retires any older pending one for that path
   (`voided=1`, never deleted — `ai_events` is immutable). The new card says it replaced an earlier proposal and shows that
   one's summary, so nothing is lost silently. A conflict caused by anything else (nightly job, toggle) keeps the guard but
   returns a plain-language reason and the card offers Discard with "ask the AI to redo it".
2. **Approvals tab.** `/approvals` route, sidebar + mobile-nav entry with a count badge (refreshes on focus/60 s),
   cards with diff, Approve / Discard, "Approve all", and a short history of recently settled items.
   Reuses `GET /api/ai/pending` and the existing confirm/reject routes; nothing new can apply.
3. **Safe auto-save (opt-in).** New OAuth scope `corpus:autosave`, own consent tick ("Let it save brand-new files and
   new projects on its own"), default **unticked**. With it, `propose_project` and `propose_write` apply immediately **only if**
   the target does not exist AND sits directly in an existing OU (never root, never `Recur/ Daily/ Plans/ Govern/ Archive/ People/`)
   AND, for projects, no `news_topics` (those start paid nightly searches). Everything else stays staged.
   Same path guards, secret scan and `sleepy` commit; its own small hourly budget; every auto-save listed in the tab with a one-tap
   **Undo** (reverts that commit). Edits, moves and deletes are never auto-applied.
4. **Hardening + docs.** Sandbox attacks (cannot overwrite an existing file, cannot reach forbidden folders, traversal,
   secrets, budget, topics force staging, connector token cannot call undo/confirm), CLAUDE.md invariant updated
   ("the connector never applies" becomes "never applies anything that exists already, and only with the autosave grant"),
   VERSION bump, canary → deploy with the user's go-ahead.

## Not doing
- Letting the AI apply because "the user said yes in chat": SLEEPY cannot tell that from a hijacked model claiming it.
- MCP elicitation (native approve prompt): would need a streaming server rewrite and Claude support is unverified. Revisit later.
