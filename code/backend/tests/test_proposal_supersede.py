"""
One pending proposal per file: a newly STAGED proposal retires older pending ones that touch
the same path (voided, never deleted) and says so; direct writers never cancel anything; a
voided proposal can no longer be applied.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import md_editor  # noqa: E402
from test_md_editor import data_root, db  # noqa: E402,F401 (fixtures)
from test_mcp import corpus, mcp_on, rpc, tool_text, _fresh_write_budget  # noqa: E402,F401 (fixtures)


def pending_ids(db):
    return [r["id"] for r in db.execute(
        "SELECT id FROM ai_events WHERE accepted IS NULL AND voided = 0 ORDER BY id")]


def write(root, rel, text="old\n"):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def test_second_staged_edit_replaces_the_first(data_root, db):
    write(data_root, "VIT/a.md")
    first = md_editor.propose_edit("VIT/a.md", "one\n", "first", db, supersede=True)
    second = md_editor.propose_edit("VIT/a.md", "two\n", "second", db, supersede=True)
    assert second["replaces"] == [{"event_id": first["event_id"], "summary": "first"}]
    assert pending_ids(db) == [second["event_id"]]
    # kept, not deleted, and flagged voided
    row = db.execute("SELECT voided, accepted FROM ai_events WHERE id = ?", (first["event_id"],)).fetchone()
    assert row["voided"] == 1 and row["accepted"] is None


def test_voided_proposal_cannot_be_applied(data_root, db):
    write(data_root, "VIT/a.md")
    first = md_editor.propose_edit("VIT/a.md", "one\n", "first", db, supersede=True)
    md_editor.propose_edit("VIT/a.md", "two\n", "second", db, supersede=True)
    with pytest.raises(ValueError, match="No pending"):
        md_editor.apply_pending(first["event_id"], db)
    with open(os.path.join(data_root, "VIT/a.md"), encoding="utf-8") as f:
        assert f.read() == "old\n"


def test_applying_the_survivor_works_after_a_replacement(data_root, db):
    write(data_root, "VIT/a.md")
    md_editor.propose_edit("VIT/a.md", "one\n", "first", db, supersede=True)
    second = md_editor.propose_edit("VIT/a.md", "two\n", "second", db, supersede=True)
    md_editor.apply_pending(second["event_id"], db)
    with open(os.path.join(data_root, "VIT/a.md"), encoding="utf-8") as f:
        assert f.read() == "two\n"


def test_different_files_do_not_interfere(data_root, db):
    write(data_root, "VIT/a.md")
    write(data_root, "VIT/b.md")
    a = md_editor.propose_edit("VIT/a.md", "x\n", "a", db, supersede=True)
    b = md_editor.propose_edit("VIT/b.md", "y\n", "b", db, supersede=True)
    assert "replaces" not in b
    assert pending_ids(db) == [a["event_id"], b["event_id"]]


def test_direct_writers_do_not_cancel_a_pending_review(data_root, db):
    """propose+apply back-to-back (task toggle, capture) never passes supersede."""
    write(data_root, "VIT/a.md")
    staged = md_editor.propose_edit("VIT/a.md", "reviewed\n", "staged", db, supersede=True)
    direct = md_editor.propose_edit("VIT/a.md", "toggled\n", "toggle", db)
    assert "replaces" not in direct
    assert staged["event_id"] in pending_ids(db)


def test_move_and_edit_on_the_same_file_replace_each_other(data_root, db):
    write(data_root, "VIT/a.md")
    edit = md_editor.propose_edit("VIT/a.md", "x\n", "edit", db, supersede=True)
    move = md_editor.propose_move("VIT/a.md", "SMTW/a.md", "move", db, supersede=True)
    assert move["replaces"][0]["event_id"] == edit["event_id"]
    # and a new edit to the move's destination retires the move
    write(data_root, "SMTW/other.md")
    edit2 = md_editor.propose_edit("SMTW/a.md", "y\n", "edit2", db, supersede=True)
    assert edit2["replaces"][0]["event_id"] == move["event_id"]


def test_delete_replaces_pending_edit(data_root, db):
    write(data_root, "VIT/a.md")
    edit = md_editor.propose_edit("VIT/a.md", "x\n", "edit", db, supersede=True)
    delete = md_editor.propose_delete("VIT/a.md", "delete", db, supersede=True)
    assert delete["replaces"][0]["event_id"] == edit["event_id"]
    assert pending_ids(db) == [delete["event_id"]]


def test_settled_proposals_are_never_touched(data_root, db):
    write(data_root, "VIT/a.md")
    first = md_editor.propose_edit("VIT/a.md", "one\n", "first", db, supersede=True)
    md_editor.reject_edit(first["event_id"], db)
    second = md_editor.propose_edit("VIT/a.md", "two\n", "second", db, supersede=True)
    assert "replaces" not in second
    row = db.execute("SELECT voided, accepted FROM ai_events WHERE id = ?", (first["event_id"],)).fetchone()
    assert row["voided"] == 0 and row["accepted"] == 0


def test_conflict_message_explains_what_to_do(data_root, db):
    write(data_root, "VIT/a.md")
    p = md_editor.propose_edit("VIT/a.md", "one\n", "p", db)
    write(data_root, "VIT/a.md", "changed by something else\n")
    with pytest.raises(md_editor.EditConflict) as exc:
        md_editor.apply_pending(p["event_id"], db)
    msg = str(exc.value)
    assert "changed on disk" in msg and "background job" in msg and "redo it" in msg


# --- through the connector and the cards --------------------------------------

def call(client, name, **args):
    return tool_text(rpc(client, "tools/call", {"name": name, "arguments": args}))


def test_connector_second_proposal_tells_the_model_it_replaced_the_first(client, mcp_on, corpus):
    # Unique path: the app-wide test DB is shared, so other tests may have pending rows on common files.
    t1, e1 = call(client, "propose_write", path="Personal/sup-a.md", content="one\n", summary="first idea")
    t2, e2 = call(client, "propose_write", path="Personal/sup-a.md", content="two\n", summary="second idea")
    assert not e1 and not e2
    out = json.loads(t2)
    assert out["replaced_earlier_proposals"] == ["[via connector] first idea"] and "replaced" in out["note"]
    assert "replaced_earlier_proposals" not in json.loads(t1)


def test_pending_list_shows_one_card_with_a_replacement_warning(client, mcp_on, corpus):
    call(client, "propose_write", path="Personal/sup-b.md", content="one\n", summary="first idea")
    call(client, "propose_write", path="Personal/sup-b.md", content="two\n", summary="second idea")
    cards = [c for c in client.get("/api/ai/pending").get_json()["pending"] if c.get("rel_path") == "Personal/sup-b.md"]
    assert len(cards) == 1
    assert cards[0]["summary"] == "second idea"
    assert any("replaces 1 earlier pending proposal" in w and "first idea" in w for w in cards[0]["warnings"])


def test_voided_card_cannot_be_confirmed_over_http(client, mcp_on, corpus):
    t1, _ = call(client, "propose_write", path="Personal/sup-c.md", content="one\n", summary="first")
    call(client, "propose_write", path="Personal/sup-c.md", content="two\n", summary="second")
    resp = client.post(f"/api/ai/edit/{json.loads(t1)['event_id']}/confirm")
    assert resp.status_code == 404
    assert not (corpus / "Personal" / "sup-c.md").exists()


def test_chat_tool_staging_drops_the_replaced_card_from_the_turn(data_root, db):
    import tools_registry
    write(data_root, "VIT/a.md")
    staged: list = []
    tools = {t.name: t for t in tools_registry.build_tools(conn=db, staged_actions=staged)}
    tools["write_file"].handler({"path": "VIT/a.md", "content": "one\n", "summary": "first"})
    tools["write_file"].handler({"path": "VIT/a.md", "content": "two\n", "summary": "second"})
    assert [a["summary"] for a in staged] == ["second"]
