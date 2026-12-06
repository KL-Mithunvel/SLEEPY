# MCP connector — SLEEPY's to-do front door for external AI apps

*Started 2026-10-26.* Lets an AI app (Claude mobile first; ChatGPT later) work with the
user's to-do list through a **remote MCP server** at `https://klm.smtw.in/mcp`.

## Update 2026-12-06 (later) — Approvals tab, one proposal per file, opt-in auto-save

Plan: `docs/MCP_APPROVALS_PLAN.md`. Triggered by two staged proposals where approving one made the other undeliverable
(each proposal stores the hash of the file it was computed against, so a second proposal on the same file goes stale).

- **One pending proposal per file.** A newly *staged* proposal (chat or connector) retires older pending ones touching the
  same path (`voided=1`, never deleted; a move also covers its destination). The new card and the tool result say it
  replaced an earlier one. Direct writers (task toggle, capture, nightly jobs) never cancel a pending review.
  A voided proposal cannot be applied. A conflict from anything else (nightly job, toggle) still returns 409 with a plain explanation.
- **Approvals tab** (`/approvals`): sidebar/mobile-nav entry with a count badge (refreshed on load, every minute, on focus),
  diff cards, Approve / Discard, "Approve all" (never includes deletes), recently-settled history
  (applied / discarded / replaced). The AI chat view just links to it.
- **Opt-in auto-save** (`corpus:autosave`, own consent tick, **off by default**, requires propose+read). With it, a new
  file/project saves immediately — but only if it does not exist, sits directly in an existing area, is <=50k chars and has no
  `news_topics`/`target_date` (they start paid nightly jobs). Existing files, root/subfolder paths, moves and deletes always
  stay staged. 10 auto-saves/hour, then staging. Commit message carries `[autosaved]`; history shows "Auto-saved" with **Undo**
  (git rm, only while the file is exactly as saved). Dev bypass never grants it. Tools tell the model when something was saved
  vs staged; `initialize.instructions` warns it to confirm area/name with the user first.
- Tests: `test_proposal_supersede.py`, `test_approvals_api.py`, `test_autosave.py`. Sandbox `t_autosave` + `t_autosave_allowance`
  (277 checks, 0 VULN). Existing grants lack `corpus:autosave`; re-add the connector and tick it to use it.

## Update 2026-12-06 — briefing, news and project creation (the connector has now been connected from real Claude and works)

Plan and rationale: `docs/MCP_EXPANSION_PLAN.md`. Three additions, one commit each, each tested before the next:

| Tool | Scope | Does |
|---|---|---|
| `get_briefing` | `briefing:read` (own consent tick-box) | Returns the **stored** morning briefing + its generated-at time. Never regenerates (a tool call must not cause an LLM call; the Today page already refreshes a stale one). Because the briefing paraphrases news without the 📰 marker, **every** line is wrapped `<untrusted_web_content>` (`untrusted.wrap_all`, splits on every Python line boundary) |
| `get_news` | `news:read` (own consent tick-box) | Recent items from `news_seen.json`, newest first; `limit` 1-50 (string arg, default 10), optional `topic` filter. Each item is **rebuilt from parsed fields** onto one physical line (hidden ``/U+2028 flattened, 📰 stripped from fields, URL kept only if plain http(s) without whitespace), then wrapped. No click/feedback/trigger tools exist |
| `propose_project` | `corpus:propose` | Stages a new `<OU>/<slug>.md` built from the fixed project template; the model supplies only `ou`, `slug`, `title`, optional `description`, `target_date`, `news_topics` and never raw markdown/frontmatter. OU must already exist; slug `[a-z0-9-]` and must not exist under **any** OU or its `Archive/`; title/description are one line that can't start a heading/list/table/fence and can't carry parser tags; `target_date` real ISO, not past; `news_topics` max 5 plain phrases (each is a paid nightly search). Staged only — the user presses Apply; shares the 60/hour write budget (validation failures don't spend it) |

`tasks:read` is always part of a grant, so a briefing-only grant also lists `get_today`/`list_projects`.
Existing connector grants lack the two new scopes (a refresh can't widen): **remove and re-add the connector in claude.ai** after deploy.
Still **not reachable:** email, admin, any unconfirmed write, anything that triggers news/briefing generation.
Tests: `test_mcp_briefing.py`, `test_mcp_news.py`, `test_mcp_project.py` (includes an apply-through-the-web-route end-to-end check).
Sandbox: `attack_mcp.py` `t_feeds` + `t_propose_project` (hostile briefing/news seeded by `sandbox_env.seed_feeds`) — 234 checks, 0 VULN; `attack_http.py` 27 / 0.

## Update 2026-11-17 — notes access + grill-me (supersedes "to-do only" below)

The user widened the scope after the first real connect attempt (Claude could see a `SMTW/weather-station.md`
project existed but could not read it). Two new OAuth scopes, each with its **own tick-box on the consent page**
(default ticked; `corpus:propose` is dropped if `corpus:read` is unticked):

| Tool | Scope | Does |
|---|---|---|
| `list_files`, `read_file`, `grep`, `search_corpus` | `corpus:read` | Thin wrappers over the **chat tools' own handlers** (`tools_registry`), so the path guards (inside root, no `db/`/dot-dirs, `.md` only, symlink-safe), grep timeout and untrusted-text labelling are the same code |
| `propose_write`, `propose_move`, `propose_delete` | `corpus:propose` | **Stage only.** Creates a pending `ai_events` row (secret scan + validation as in chat). The connector cannot apply it: `/api/*` rejects connector tokens and no tool applies. The user presses Apply in the web UI (AI view loads `GET /api/ai/pending` cards, flagged "Proposed by a connected AI app"). Summary carries the `[via connector] ` prefix, which is how the UI recognises the origin. Counts against the 60/hour write budget |

Still **not reachable** (as of this update; see 2026-12-06 above for what changed): email, admin, direct (unconfirmed) writes.
Trade-off accepted by the user: a read grant puts the whole corpus (incl. `inbox.md`, which holds web-sourced
news lines) in front of the external app's model, so a prompt-injected app can read and *propose*, never *apply*.

**Grill-me over MCP:** `initialize.instructions` carries an always-on "ask, don't guess" rule (ONE question,
2–4 options from real data, last option "something else"), and the server offers an MCP prompt `grill_me`
(`prompts/list`, `prompts/get`) for an explicit interview. The server is stateless/JSON-only, so it cannot
ask the user itself — the client's model does the asking. Web chat equivalent: the `ask_user` tool renders
buttons + a type-your-own box (`SystemPrompt.MD` "When Uncertain").

**Existing grants don't widen:** a refresh can't add scopes, so re-approve the connector to get the notes tools.
`tooling/sandbox/attack_mcp.py` now has `t_notes_access` (167 checks, 0 VULN); `test_mcp_corpus.py` has the unit tests.

## Scope — original design (to-do only; kept for history)

The connector was first built as a **to-do front door, not a second copy of the app.** External apps got a fixed
list of tools and nothing else:

| Tool | Scope | Does |
|---|---|---|
| `get_today` | `tasks:read` | Today's curated task list (`<OU>/Daily/<today>.md` → `## Tasks`) |
| `list_projects` | `tasks:read` | Active project names + `rel_path` (titles only, no body text) |
| `add_task` | `tasks:write` | Add a task to today's list, tagged to an *active* project; idempotent |
| `capture` | `tasks:write` | Append a line to `inbox.md` |
| `toggle_task` | `tasks:write` | Mark done — only a line currently on today's open list |

**Not reachable, by construction (no tool exists):** news feed, morning briefing (embeds inbox text),
file read/write, corpus search, move/delete/rewrite, admin, email. `test_no_file_or_search_tools_exist`
pins that. Every write tool wraps existing `task_scan` code, so path guards, the secret scan and the
`sleepy` git commit still apply.

## Phases

| # | Phase | State |
|---|---|---|
| 1 | Protocol layer (`mcp_server.py`), transport (`mcp_bp.py`), read tools, `MCP_ENABLED` flag (default off) | ✅ 2026-10-26 |
| 2 | Write tools: `add_task`, `capture`, `toggle_task` + hostile-argument handling + write rate limit | ✅ 2026-10-26 |
| 3 | OAuth 2.1 authorization server: metadata, dynamic client registration, consent page, PKCE token endpoint, scoped/revocable tokens. `/mcp` accepts **only** connector tokens; connector tokens are refused on `/api/*` | ✅ 2026-10-26 |
| 4 | Sandbox attack script (`tooling/sandbox/attack_mcp.py`, 140 checks), JSON-RPC batch cap, CLAUDE.md update | ✅ 2026-10-26 |
| — | Deploy (needs the user's go-ahead; canary-gated) and add the connector in claude.ai | pending |


## Design decisions

- **Hand-rolled JSON-RPC, stateless, JSON-only.** No SSE, no sessions. The official SDK is async/ASGI
  and a poor fit for single-worker Flask + gunicorn; the surface we serve (`initialize`, `ping`,
  `tools/list`, `tools/call`) is ~100 lines.
- **Scopes are enforced server-side.** A tool the token's scopes don't cover is absent from
  `tools/list` *and* uncallable by name.
- **Tool output is untrusted-labelled** (`untrusted.mark_untrusted`) like every other path that
  hands corpus text to a model.
- **Origin check.** A request carrying an `Origin` header must be in `MCP_ALLOWED_ORIGINS`
  (default `https://claude.ai`); server-side connector calls send none.
- **Write tools treat arguments as hostile** (the model driving them may have read attacker text
  elsewhere in its chat): input collapsed to one line, `<!-- -->` stripped, `priority:`/`due:`/`^p:`/
  file-path syntax refused in task text, project must be in the active-project list, `toggle_task`
  only accepts a line that `scan_todays_tasks` currently returns, and writes are capped at 60/hour
  (in-process; the backend runs one gunicorn worker).
- **Shared code, not copies:** `capture_to_inbox` and `single_line` moved into `task_scan` so the web
  UI and the connector use identical logic.

## OAuth layer (phase 3)

What the user sees: add the connector in Claude → Claude opens the SLEEPY consent page → sign in with the
normal username/password → tick/untick **Allow changes** → Approve. Claude never sees the password or a
web-session token.

| Piece | Where |
|---|---|
| Rules + storage (PKCE, codes, rotation, revocation) | `oauth_store.py`, tables `oauth_clients/codes/tokens` (migration 11) |
| Discovery, registration, consent page, `/oauth/token`, `/oauth/revoke` | `oauth_bp.py` |
| `/mcp` bearer check + `WWW-Authenticate` pointer | `mcp_bp.py` |
| CLI | `manage_users.py list-connectors` / `revoke-connectors <user>` (reset-password and delete-user also revoke) |

Security properties (each has a test in `tests/test_oauth.py`):

- **Two credential families that cannot be swapped.** Connector tokens are opaque (`sla_…`/`slr_…`), stored
  as sha256 only; the web session is an HS256 JWT. `/mcp` accepts only the former, `/api/*` only the latter.
- **PKCE S256 mandatory**, codes single-use and 60 s; replaying a spent code or a spent refresh token revokes
  the whole grant ("family"). Refresh tokens rotate; scope can narrow on refresh, never widen.
- **Redirect allowlist is the real gatekeeper.** Registration is open (that is how connectors work), so a
  client can only be sent a code at an exact URI from `OAUTH_ALLOWED_REDIRECT_URIS` (default: Claude's two
  callbacks). Unknown client / unregistered redirect → error page, never a redirect. Loopback callbacks only
  with `OAUTH_ALLOW_LOOPBACK_REDIRECTS`, which the config refuses to boot with in prod.
- **Sign-in shares the web login's lockout and `login_events`** — five wrong passwords lock both.
- **Lifetimes:** access 60 min, refresh 30 days (rotating), whole grant 90 days from the password entry,
  then re-approve. Deleting the user or resetting their password revokes everything.
- **Discovery URLs come from `PUBLIC_BASE_URL`**, never the Host header. Prod refuses to boot with
  `MCP_ENABLED` and a non-https base URL.
- **Consent page:** server-rendered, no JavaScript, `frame-ancestors 'none'`, no-store. The final hop back
  to the app is a 200 page with a meta refresh, not a 302 — the site CSP's `form-action 'self'` makes Chrome
  block the redirect that follows a form POST.
- Known trade-off: a refresh response lost in transit makes the retry look like token theft and ends the
  grant (re-approve once). Chosen over a replay grace window.

## Switching it on

1. **Env** *(done 2026-10-26, in `docker-compose.yml`, backend service only)*: `MCP_ENABLED=1`,
   `PUBLIC_BASE_URL=https://klm.smtw.in`. Turn it off again by setting `MCP_ENABLED=0` and redeploying —
   every `/mcp` and `/oauth/*` route then 404s.
2. **nginx** *(done 2026-10-26 on the box)*: the `sleepy_oauth` throttle zone plus `/oauth/`,
   `/.well-known/oauth-*` and `/mcp` locations were spliced into `/etc/nginx/nginx.conf` (backup left at
   `nginx.conf.bak-20261026-*`, `nginx -t` green, reloaded). `tooling/nginx-klm.smtw.in.conf` holds the same
   blocks. Note the box's live config is *older* than that reference file in other respects (no
   `sleepy_login` throttle on `/api/auth/login`, no `client_max_body_size`) — not touched here.
3. **Deploy** through the canary gate (`main` → `canary` → CI green → `prod` → `tooling/deploy-prod.sh`).
4. **Connect:** in the Claude app/site → Settings → Connectors → *Add custom connector* →
   `https://klm.smtw.in/mcp`. Claude opens the SLEEPY consent page; sign in, leave **Allow changes** ticked
   (or untick for read-only), Approve.
5. If the consent page says the redirect address does not match, the app's callback differs from the
   default — add that exact URL to `OAUTH_ALLOWED_REDIRECT_URIS`.

Revoking: `manage_users.py list-connectors` / `revoke-connectors <user>` on the box, or remove the connector
in Claude (it calls `/oauth/revoke`).

## Verification record (2026-10-26)

- Backend suite green (see CLAUDE.md for the count); `tests/test_mcp.py`, `tests/test_oauth.py` cover protocol,
  tools, hostile arguments, the whole OAuth flow, replay/rotation, scope, and token-family separation.
- Sandbox (production posture, throwaway corpus): `attack_http.py` 26 checks / 0 VULN (the connector
  routes are excluded from its "every route needs a token" sweep and covered by `attack_mcp.py`),
  `attack_mcp.py` 140 checks / 0 VULN, run twice back-to-back.
- Found by planning the attacks, fixed before they ran: an unbounded JSON-RPC batch (`MAX_BATCH = 10`).
- Not testable here: the real Claude client and the real nginx. First live connect is the final check —
  if Claude reports a redirect URI problem, add that exact callback to `OAUTH_ALLOWED_REDIRECT_URIS`.

## Status — historical (as of 2026-10-27; the first real connect has since happened and works, confirmed by the user 2026-12-06)

Server side is deployed and verified; **the connector has never been connected from a real Claude client.**
Pick up here:

1. **First real connect (the user's step).** From a device that can reach `klm.smtw.in` (the dev PC's
   Fortinet firewall 403s it — use a phone on mobile data): claude.ai → Settings → Connectors → add custom
   connector → `https://klm.smtw.in/mcp` → sign in on the SLEEPY consent page → leave "Allow changes" ticked
   (or untick for read-only) → Approve → enable it in a chat. Menu names and plan availability are unverified.
2. **Then test** with "What's on my list today?", "Add 'order resin' to Magnet Embedding", "Note: …".
3. **Likely first failure:** consent page says the redirect address doesn't match → Claude's real callback
   differs from the two defaults (set from memory). Add the exact URL to `OAUTH_ALLOWED_REDIRECT_URIS` in
   `docker-compose.yml` (backend env) and ship via the canary gate.
4. **Still unverified:** the successful DCR → consent → token flow on prod (deliberately not run, it writes
   to the prod DB); `manage_users.py list-connectors|revoke-connectors` inside the container (the
   `docker compose exec backend uv run python code/backend/manage_users.py …` form is untested); whether a
   lost refresh response forces re-approval.
5. **Later:** ChatGPT (needs its callback URL on the allowlist; plan/support unverified).

Live state: `MCP_ENABLED=1` + `PUBLIC_BASE_URL=https://klm.smtw.in` in `docker-compose.yml`; box runs
`2cb7c42`. Box nginx (`/etc/nginx/nginx.conf`) has the `/oauth/`, `/.well-known/oauth-`, `/mcp` locations,
`sleepy_oauth` and `sleepy_login` zones, and `client_max_body_size 2m` (backups `nginx.conf.bak-20261026-*`,
`nginx.conf.bak-20261027-074631`). Kill switch: `MCP_ENABLED=0` + redeploy.
