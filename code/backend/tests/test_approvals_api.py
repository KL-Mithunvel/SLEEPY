"""
Approvals tab backend: the pending list flags connector-originated cards, the history endpoint
reports applied / discarded / replaced items, and a stale proposal stays pending with a 409.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_mcp import corpus, mcp_on, rpc, tool_text, _fresh_write_budget  # noqa: E402,F401 (fixtures)


def propose(client, path, content, summary):
    text, err = tool_text(rpc(client, "tools/call", {"name": "propose_write",
                                                      "arguments": {"path": path, "content": content, "summary": summary}}))
    assert not err, text
    return json.loads(text)["event_id"]


def history(client):
    return {h["event_id"]: h for h in client.get("/api/ai/approvals/history").get_json()["history"]}


def test_connector_cards_are_flagged(client, mcp_on, corpus):
    eid = propose(client, "Personal/appr-a.md", "x\n", "idea")
    card = next(c for c in client.get("/api/ai/pending").get_json()["pending"] if c["event_id"] == eid)
    assert card["via_connector"] is True and card["summary"] == "idea"


def test_history_reports_applied_discarded_and_replaced(client, mcp_on, corpus):
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=corpus, check=True)

    replaced = propose(client, "Personal/appr-b.md", "one\n", "first")
    applied = propose(client, "Personal/appr-b.md", "two\n", "second")        # replaces `replaced`
    assert client.post(f"/api/ai/edit/{applied}/confirm").status_code == 200
    discarded = propose(client, "Personal/appr-c.md", "x\n", "nope")
    assert client.post(f"/api/ai/edit/{discarded}/reject").status_code == 200

    h = history(client)
    assert h[applied]["status"] == "applied" and h[applied]["summary"] == "second"
    assert h[discarded]["status"] == "discarded"
    assert h[replaced]["status"] == "replaced" and h[replaced]["path"] == "Personal/appr-b.md"


def test_pending_cards_are_not_in_history(client, mcp_on, corpus):
    eid = propose(client, "Personal/appr-d.md", "x\n", "waiting")
    assert eid not in history(client)


def test_stale_proposal_returns_409_and_stays_pending(client, mcp_on, corpus):
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=corpus, check=True)
    eid = propose(client, "ABOUT.md", "proposed\n", "edit about")
    (corpus / "ABOUT.md").write_text("someone else edited this\n", encoding="utf-8")
    resp = client.post(f"/api/ai/edit/{eid}/confirm")
    assert resp.status_code == 409 and "redo it" in resp.get_json()["error"]
    assert any(c["event_id"] == eid for c in client.get("/api/ai/pending").get_json()["pending"])
    assert (corpus / "ABOUT.md").read_text(encoding="utf-8") == "someone else edited this\n"
    assert client.post(f"/api/ai/edit/{eid}/reject").status_code == 200
    assert not any(c["event_id"] == eid for c in client.get("/api/ai/pending").get_json()["pending"])
