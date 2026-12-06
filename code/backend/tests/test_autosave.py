"""
Opt-in auto-save (scope corpus:autosave): a connector that was granted it saves a BRAND-NEW file
directly inside an existing area without waiting for review. Everything else stays staged. Goes through
the real consent page and token flow so the tick-box itself is covered.
"""

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import config  # noqa: E402
import local_db  # noqa: E402
import mcp_server  # noqa: E402
import mcp_tools  # noqa: E402
import md_editor  # noqa: E402
from test_mcp import corpus  # noqa: E402,F401 (fixture)
from test_oauth import oauth_env, register, pkce, get_code, exchange, mcp  # noqa: E402,F401 (autouse fixture + helpers)


@pytest.fixture(autouse=True)
def _fresh_budgets():
    mcp_tools._autosave_times.clear()
    mcp_tools._write_times.clear()
    yield
    mcp_tools._autosave_times.clear()
    mcp_tools._write_times.clear()


def token_with(client, *, autosave=True, propose=True, notes=True):
    cid = register(client)
    verifier, challenge = pkce()
    extra = {}
    if notes:
        extra["allow_notes"] = "1"
    if propose:
        extra["allow_propose"] = "1"
    if autosave:
        extra["allow_autosave"] = "1"
    code = get_code(client, cid, challenge, **extra)
    resp = exchange(client, cid, code, verifier)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def call(client, token, name, **args):
    resp = mcp(client, token, "tools/call", {"name": name, "arguments": args})
    result = resp.get_json()["result"]
    return result["content"][0]["text"], result["isError"]


def as_web_user(monkeypatch):
    """Flip to dev bypass so /api/* works for the web-UI side of a test; /mcp still checks any Bearer for real."""
    monkeypatch.setattr(config, "DEV_AUTH_BYPASS", True)


def scopes_of(tok):
    return set(tok["scope"].split())


# --- the consent tick -----------------------------------------------------------

def test_not_granted_unless_ticked(client, corpus):
    assert "corpus:autosave" not in scopes_of(token_with(client, autosave=False))


def test_granted_when_ticked(client, corpus):
    assert "corpus:autosave" in scopes_of(token_with(client))


def test_cannot_be_granted_without_propose(client, corpus):
    assert "corpus:autosave" not in scopes_of(token_with(client, propose=False))


def test_cannot_be_granted_without_notes(client, corpus):
    s = scopes_of(token_with(client, notes=False))
    assert "corpus:autosave" not in s and "corpus:propose" not in s


def test_consent_page_offers_it_unticked(client):
    cid = register(client)
    _, challenge = pkce()
    page = client.get("/oauth/authorize", query_string={
        "client_id": cid, "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "response_type": "code",
        "state": "s", "code_challenge": challenge, "code_challenge_method": "S256"}).get_data(as_text=True)
    assert 'name="allow_autosave"' in page and "without asking" in page
    box = page[page.index('name="allow_autosave"'):].split(">", 1)[0]
    assert "checked" not in box


def test_instructions_warn_only_when_granted():
    assert "AUTO-SAVE is on" in mcp_server._instructions({"corpus:propose", "corpus:autosave"})
    assert "AUTO-SAVE" not in mcp_server._instructions({"corpus:propose"})


# --- what it saves ---------------------------------------------------------------

def test_new_project_is_saved_immediately(client, corpus):
    tok = token_with(client)["access_token"]
    text, err = call(client, tok, "propose_project", ou="VIT", slug="auto-one", title="Auto One",
                     description="Saved without review.")
    assert not err
    out = json.loads(text)
    assert out["saved"] is True and out["applied"] is True and "staged" not in out
    assert "Approvals" in out["next_step"] and len(out["commit"]) == 8
    body = (corpus / "VIT" / "auto-one.md").read_text(encoding="utf-8")
    assert "key: auto-one" in body and "# Auto One" in body


def test_new_note_in_an_area_is_saved(client, corpus):
    tok = token_with(client)["access_token"]
    text, err = call(client, tok, "propose_write", path="Personal/idea.md", content="# Idea\n", summary="an idea")
    assert not err and json.loads(text)["saved"] is True
    assert (corpus / "Personal" / "idea.md").exists()


def test_commit_is_authored_by_sleepy_and_marked(client, corpus):
    tok = token_with(client)["access_token"]
    call(client, tok, "propose_write", path="Personal/idea2.md", content="# Idea\n", summary="an idea")
    log = subprocess.run(["git", "log", "-1", "--format=%an <%ae>|%s"], cwd=corpus, capture_output=True, text=True).stdout
    assert log.startswith("sleepy <sleepy@smtw.in>|AI: [via connector] [autosaved] an idea")


# --- what it must NOT save -------------------------------------------------------

def test_without_the_grant_the_same_call_only_stages(client, corpus):
    tok = token_with(client, autosave=False)["access_token"]
    text, err = call(client, tok, "propose_project", ou="VIT", slug="needs-review", title="Needs Review")
    assert not err and json.loads(text)["staged"] is True
    assert not (corpus / "VIT" / "needs-review.md").exists()


@pytest.mark.parametrize("path", [
    "VIT/magnet.md",            # exists
    "ABOUT.md",                 # exists, root
    "brand-new-root.md",        # root level
    "Nope/x.md",                # area that does not exist
    "VIT/Daily/x.md",           # subfolder
    "VIT/Recur/x.md",
    "VIT/Plans/x.md",
    "VIT/Archive/x.md",
    "VIT/People/x.md",
    "VIT/sub/dir/x.md",
])
def test_ineligible_paths_stay_staged(client, corpus, path):
    tok = token_with(client)["access_token"]
    text, err = call(client, tok, "propose_write", path=path, content="# x\n", summary="s")
    assert not err and json.loads(text).get("staged") is True, path
    assert not (corpus / path).exists() or path in ("VIT/magnet.md", "ABOUT.md")


@pytest.mark.parametrize("path", ["VIT/a\x00b.md", "VIT/a\nb.md", "VIT/a\x1bb.md", "VIT/a\x7fb.md"])
def test_control_characters_in_the_path_are_never_autosaved(client, corpus, path):
    tok = token_with(client)["access_token"]
    text, _ = call(client, tok, "propose_write", path=path, content="# c\n", summary="s")
    assert '"saved": true' not in text
    assert not mcp_tools._autosave_eligible(path, "# c\n")


def test_existing_file_is_never_overwritten(client, corpus):
    before = (corpus / "VIT" / "magnet.md").read_text(encoding="utf-8")
    tok = token_with(client)["access_token"]
    text, _ = call(client, tok, "propose_write", path="VIT/magnet.md", content="# wiped\n", summary="s")
    assert json.loads(text)["staged"] is True
    assert (corpus / "VIT" / "magnet.md").read_text(encoding="utf-8") == before


@pytest.mark.parametrize("extra", [{"target_date": "2099-01-01"}, {"news_topics": "solar"}])
def test_paid_nightly_jobs_force_review(client, corpus, extra):
    tok = token_with(client)["access_token"]
    text, err = call(client, tok, "propose_project", ou="VIT", slug="costly", title="Costly", **extra)
    assert not err and json.loads(text)["staged"] is True
    assert not (corpus / "VIT" / "costly.md").exists()


@pytest.mark.parametrize("front", ["news_topics: [a]", "target_date: 2099-01-01", "  News_Topics : x"])
def test_raw_write_with_cost_keys_force_review(client, corpus, front):
    tok = token_with(client)["access_token"]
    text, _ = call(client, tok, "propose_write", path="VIT/sneaky.md",
                   content=f"---\nkey: sneaky\nstatus: active\n{front}\n---\n# S\n", summary="s")
    assert json.loads(text)["staged"] is True and not (corpus / "VIT" / "sneaky.md").exists()


def test_oversized_content_stays_staged(client, corpus):
    tok = token_with(client)["access_token"]
    text, _ = call(client, tok, "propose_write", path="VIT/big.md",
                   content="x" * (mcp_tools.AUTOSAVE_MAX_CONTENT + 1), summary="s")
    assert json.loads(text)["staged"] is True and not (corpus / "VIT" / "big.md").exists()


def test_moves_and_deletes_are_never_saved(client, corpus):
    tok = token_with(client)["access_token"]
    t1, _ = call(client, tok, "propose_move", src_path="SMTW/old.md", dst_path="VIT/old.md", summary="s")
    t2, _ = call(client, tok, "propose_delete", path="Personal/home.md", summary="s")
    assert json.loads(t1)["staged"] is True and json.loads(t2)["staged"] is True
    assert (corpus / "SMTW" / "old.md").exists() and (corpus / "Personal" / "home.md").exists()
    assert not (corpus / "VIT" / "old.md").exists()


def test_secret_scan_still_blocks_an_autosave(client, corpus):
    tok = token_with(client)["access_token"]
    _, err = call(client, tok, "propose_write", path="VIT/leaky.md",
                  content="key: sk-ant-api03-" + "A" * 40 + "\n", summary="s")
    assert err and not (corpus / "VIT" / "leaky.md").exists()


def test_hourly_allowance_falls_back_to_staging_not_an_error(client, corpus, monkeypatch):
    monkeypatch.setattr(mcp_tools, "AUTOSAVE_LIMIT", 2)
    tok = token_with(client)["access_token"]
    results = [json.loads(call(client, tok, "propose_write", path=f"Personal/n{i}.md", content="# n\n", summary="s")[0])
               for i in range(3)]
    assert [r.get("saved", False) for r in results] == [True, True, False]
    assert results[2]["staged"] is True and not (corpus / "Personal" / "n2.md").exists()


def test_autosave_also_spends_the_write_budget(client, corpus, monkeypatch):
    monkeypatch.setattr(mcp_tools, "WRITE_LIMIT", 1)
    tok = token_with(client)["access_token"]
    assert not call(client, tok, "propose_write", path="Personal/w1.md", content="# a\n", summary="s")[1]
    assert call(client, tok, "propose_write", path="Personal/w2.md", content="# b\n", summary="s")[1]


# --- undo ------------------------------------------------------------------------

def saved_event(client, tok, path="Personal/undo-me.md"):
    text, err = call(client, tok, "propose_write", path=path, content="# keep?\n", summary="maybe")
    assert not err
    return json.loads(text)["event_id"]


def test_history_marks_it_autosaved_and_undoable_then_undo_removes_it(client, corpus, monkeypatch):
    tok = token_with(client)["access_token"]
    eid = saved_event(client, tok)
    as_web_user(monkeypatch)
    item = next(h for h in client.get("/api/ai/approvals/history").get_json()["history"] if h["event_id"] == eid)
    assert item["autosaved"] is True and item["undoable"] is True and item["status"] == "applied"
    assert item["summary"] == "maybe"          # markers stripped for display

    resp = client.post(f"/api/ai/approvals/{eid}/undo")
    assert resp.status_code == 200 and resp.get_json()["undone"] is True
    assert not (corpus / "Personal" / "undo-me.md").exists()
    item = next(h for h in client.get("/api/ai/approvals/history").get_json()["history"] if h["event_id"] == eid)
    assert item["undoable"] is False


def test_second_undo_is_refused(client, corpus, monkeypatch):
    tok = token_with(client)["access_token"]
    eid = saved_event(client, tok, "Personal/undo-twice.md")
    as_web_user(monkeypatch)
    assert client.post(f"/api/ai/approvals/{eid}/undo").status_code == 200
    assert client.post(f"/api/ai/approvals/{eid}/undo").status_code == 409


def test_undo_refuses_when_the_file_was_edited_since(client, corpus, monkeypatch):
    tok = token_with(client)["access_token"]
    eid = saved_event(client, tok, "Personal/edited.md")
    (corpus / "Personal" / "edited.md").write_text("# I added my own work\n", encoding="utf-8")
    as_web_user(monkeypatch)
    resp = client.post(f"/api/ai/approvals/{eid}/undo")
    assert resp.status_code == 409 and "Projects view" in resp.get_json()["error"]
    assert (corpus / "Personal" / "edited.md").read_text(encoding="utf-8") == "# I added my own work\n"


def test_undo_only_applies_to_autosaved_new_files(client, corpus, monkeypatch):
    tok = token_with(client, autosave=False)["access_token"]
    text, _ = call(client, tok, "propose_write", path="Personal/staged.md", content="# s\n", summary="s")
    eid = json.loads(text)["event_id"]
    as_web_user(monkeypatch)
    assert client.post(f"/api/ai/edit/{eid}/confirm").status_code == 200       # a normal approval...
    assert client.post(f"/api/ai/approvals/{eid}/undo").status_code == 404     # ...is not an auto-save
    assert (corpus / "Personal" / "staged.md").exists()


def test_connector_token_cannot_call_undo(client, corpus):
    tok = token_with(client)["access_token"]
    eid = saved_event(client, tok, "Personal/no-undo.md")
    resp = client.post(f"/api/ai/approvals/{eid}/undo", headers={"Authorization": f"Bearer {tok}"})
    assert resp.status_code in (401, 403)
    assert (corpus / "Personal" / "no-undo.md").exists()


def test_dev_bypass_never_autosaves(client, corpus, monkeypatch):
    """The unauthenticated local dev path must keep proposals staged."""
    monkeypatch.setattr(config, "DEV_AUTH_BYPASS", True)
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "propose_write", "arguments": {"path": "Personal/dev.md", "content": "# d\n", "summary": "s"}}})
    out = json.loads(resp.get_json()["result"]["content"][0]["text"])
    assert out["staged"] is True and not (corpus / "Personal" / "dev.md").exists()
