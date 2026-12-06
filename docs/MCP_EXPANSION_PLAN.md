# MCP expansion plan — briefing, news, project creation

*(written 2026-12-06; the connector itself was confirmed working from real Claude the same day)*

## Starting point
- Files over MCP already exist (2026-11-17): `list_files`, `read_file`, `grep`, `search_corpus`, plus staged `propose_write|move|delete`. Not part of this plan.
- News and the briefing were blocked on purpose (both carry web text); `test_mcp.py::test_no_direct_write_news_or_briefing_tools_exist` pinned that.
- Nothing created a project except the chat AI writing a raw file.

## Decisions
- `propose_project` is **staged** (the user presses Apply in the web UI; no MCP tool applies anything).
- Briefing and news are **separate scopes** (`briefing:read`, `news:read`).

## Phases — one commit each, tests green + live check before the next

1. **`get_briefing`** (read-only, scope `briefing:read`). Returns the stored briefing + generated-at; never regenerates (no LLM call from a tool call). Output wrapped as untrusted.
2. **`get_news`** (read-only, scope `news:read`). `limit` (cap 50) + optional `topic`. Bullets parsed and re-assembled from validated fields, wrapped as untrusted, hidden line breaks/tags neutralised. No click/feedback/trigger tools.
3. **`propose_project`** (staged, scope `corpus:propose`). Args `ou`, `slug`, `title`, optional `description`, `target_date`, `news_topics`. OU must already exist, slug `[a-z0-9-]+` and unused, single-line fields, tags refused, ISO dates. Frontmatter generated from a template. Shares the write budget and path guards.
4. **Hardening + docs.** Extend `tooling/sandbox/attack_mcp.py`, update `docs/MCP_CONNECTOR.md` and CLAUDE.md, bump `VERSION`.

## Notes
- Existing connector grants lack the two new scopes; remove and re-add the connector in claude.ai after deploy.
- Deploy follows the usual main → canary → CI green → ask-first deploy flow.
