"""
MCP connector — propose_project (scope corpus:propose). Stages a project file built from the
fixed template; the model never supplies raw markdown/frontmatter. Nothing is written until the
user applies it in the web UI.
"""

import json
import os
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import mcp_tools  # noqa: E402
from test_mcp import corpus, mcp_on, rpc, tool_text, _fresh_write_budget  # noqa: F401 (fixtures)

TODAY = date.today().isoformat()
FUTURE = (date.today() + timedelta(days=30)).isoformat()


def propose(client, **args):
    return tool_text(rpc(client, "tools/call", {"name": "propose_project", "arguments": args}))


def staged_content(client, path):
    pending = client.get("/api/ai/pending").get_json()["pending"]
    card = next(p for p in pending if p.get("rel_path") == path)
    return card["diff"] if "diff" in card else json.dumps(card)


def test_needs_the_propose_scope():
    assert "propose_project" in {t["name"] for t in mcp_tools.list_tools({"corpus:propose"})}
    assert "propose_project" not in {t["name"] for t in mcp_tools.list_tools({"corpus:read", "tasks:write"})}
    with pytest.raises(mcp_tools.UnknownTool):
        mcp_tools.call_tool("propose_project", {"ou": "VIT", "slug": "x", "title": "x"}, {"corpus:read"}, lambda: None)


def test_stages_a_templated_project_and_writes_nothing(client, mcp_on, corpus):
    text, err = propose(client, ou="VIT", slug="solar-tracker", title="Solar Tracker",
                        description="Build a sun-following panel mount.", target_date=FUTURE,
                        news_topics="solar tracking, servo control")
    assert not err
    out = json.loads(text)
    assert out["staged"] is True and out["project"] == "VIT/solar-tracker.md" and "NOT applied" in out["next_step"]
    assert not (corpus / "VIT" / "solar-tracker.md").exists()

    body = staged_content(client, "VIT/solar-tracker.md")
    for want in ("key: solar-tracker", "status: active", f"started: {TODAY}", f"target_date: {FUTURE}",
                 "news_topics: [solar tracking, servo control]", "# Solar Tracker", "## Goal",
                 "Build a sun-following panel mount.", "## Tasks", "## AI Notes"):
        assert want in body, want


def test_minimal_project_omits_optional_frontmatter(client, mcp_on, corpus):
    _, err = propose(client, ou="Personal", slug="garden", title="Garden")
    assert not err
    body = staged_content(client, "Personal/garden.md")
    assert "target_date" not in body and "news_topics" not in body and "(to be written)" in body


def test_unknown_ou_lists_the_real_ones(client, mcp_on, corpus):
    text, err = propose(client, ou="Imaginary", slug="x", title="X")
    assert err and "VIT" in text and "SMTW" in text


@pytest.mark.parametrize("ou", ["../x", "VIT/Daily", "db", "Archive", ".git", "vit", ""])
def test_ou_must_be_an_existing_area(client, mcp_on, corpus, ou):
    _, err = propose(client, ou=ou, slug="x", title="X")
    assert err


@pytest.mark.parametrize("slug", ["../evil", "Has Space", "UPPER", "a/b", "a.md", "-lead", "trail-", "a--b", "x" * 61, ""])
def test_bad_slug_refused(client, mcp_on, corpus, slug):
    _, err = propose(client, ou="VIT", slug=slug, title="X")
    assert err


def test_duplicate_slug_refused_even_under_another_ou(client, mcp_on, corpus):
    (corpus / "SMTW" / "Archive").mkdir()
    (corpus / "SMTW" / "Archive" / "old-one.md").write_text("# x", encoding="utf-8")
    for ou, slug in (("VIT", "magnet"), ("SMTW", "magnet"), ("Personal", "old-one"), ("VIT", "home")):
        text, err = propose(client, ou=ou, slug=slug, title="Dup")
        assert err and "already exists" in text, (ou, slug)


@pytest.mark.parametrize("field,value", [
    ("title", "## Tasks"),
    ("title", "- [ ] sneaky"),
    ("title", "do it priority:high"),
    ("title", "see VIT/magnet.md"),
    ("title", "   "),
    ("description", "# Heading injection"),
    ("description", "- [ ] injected task"),
    ("description", "```"),
    ("description", "| a | b |"),
    ("description", "text due:2026-12-30"),
    ("description", "x ^p:abcdef12"),
])
def test_hostile_prose_refused(client, mcp_on, corpus, field, value):
    args = {"ou": "VIT", "slug": "ok-slug", "title": "Fine title", field: value}
    _, err = propose(client, **args)
    assert err, (field, value)


def test_newlines_in_prose_are_flattened_not_injected(client, mcp_on, corpus):
    _, err = propose(client, ou="VIT", slug="flat", title="Line one\n## Tasks\n- [ ] injected",
                     description="para\n\n## Decisions\n- [ ] more")
    assert not err
    lines = [l[1:] for l in staged_content(client, "VIT/flat.md").splitlines() if l.startswith("+") and l[1:].strip()]
    assert lines.count("## Tasks") == 1 and lines.count("## Decisions") == 1
    assert not any(l.startswith("- [") for l in lines)  # nothing became a task line
    assert "# Line one ## Tasks - [ ] injected" in lines  # the title stayed one flat line


@pytest.mark.parametrize("bad", ["2026-13-45", "2020-01-01", (date.today() - timedelta(days=1)).isoformat(),
                                 "tomorrow", "2026/12/30"])
def test_bad_or_past_target_date_refused(client, mcp_on, corpus, bad):
    _, err = propose(client, ou="VIT", slug="dated", title="Dated", target_date=bad)
    assert err


def test_today_is_an_acceptable_deadline(client, mcp_on, corpus):
    _, err = propose(client, ou="VIT", slug="due-today", title="Due today", target_date=TODAY)
    assert not err


@pytest.mark.parametrize("topics", ["a]\nstatus: archived", "x: y", "a, b, c, d, e, f", "ok, <script>",
                                    "topic\nkey: hijack", "x" * 70, "[a]", "a#b"])
def test_bad_news_topics_refused(client, mcp_on, corpus, topics):
    _, err = propose(client, ou="VIT", slug="newsy", title="Newsy", news_topics=topics)
    assert err, topics


def test_news_topics_deduped_and_trimmed(client, mcp_on, corpus):
    _, err = propose(client, ou="VIT", slug="topics", title="T", news_topics="  Solar ,solar,  wind  ,")
    assert not err
    assert "news_topics: [Solar, wind]" in staged_content(client, "VIT/topics.md")


def test_unexpected_or_raw_content_arguments_refused(client, mcp_on, corpus):
    for extra in ("content", "path", "status", "owner", "frontmatter"):
        _, err = propose(client, ou="VIT", slug="x", title="X", **{extra: "y"})
        assert err, extra


def test_missing_required_arguments(client, mcp_on, corpus):
    _, err = propose(client, ou="VIT", slug="x")
    assert err


def test_counts_against_the_write_budget(client, mcp_on, corpus, monkeypatch):
    monkeypatch.setattr(mcp_tools, "WRITE_LIMIT", 1)
    assert not propose(client, ou="VIT", slug="one", title="One")[1]
    assert propose(client, ou="VIT", slug="two", title="Two")[1]


def test_validation_failures_do_not_spend_the_budget(client, mcp_on, corpus, monkeypatch):
    monkeypatch.setattr(mcp_tools, "WRITE_LIMIT", 1)
    for _ in range(5):
        assert propose(client, ou="Nope", slug="x", title="X")[1]
    assert not propose(client, ou="VIT", slug="fine", title="Fine")[1]


def test_applied_project_is_a_valid_project_the_rest_of_the_app_accepts(client, mcp_on, corpus):
    """Stage over MCP, apply through the web confirm route, then check discovery + housekeeping."""
    import subprocess
    import housekeeping
    import task_scan
    subprocess.run(["git", "init", "-q"], cwd=corpus, check=True)

    text, err = propose(client, ou="VIT", slug="e2e-project", title="E2E Project",
                        description="Prove the template is valid.", target_date=FUTURE, news_topics="batteries")
    assert not err
    event_id = json.loads(text)["event_id"]
    resp = client.post(f"/api/ai/edit/{event_id}/confirm")
    assert resp.status_code == 200, resp.get_data(as_text=True)

    path = corpus / "VIT" / "e2e-project.md"
    assert path.exists()
    assert "VIT/e2e-project.md" in {p["rel_path"] for p in task_scan.list_active_projects(str(corpus))}
    fm, _ = task_scan._parse_fm(path.read_text(encoding="utf-8"))
    assert fm["key"] == "e2e-project" and fm["status"] == "active"
    findings = housekeeping.check_missing_frontmatter(str(corpus), "ADMIN")
    assert not [f for f in findings if "e2e-project" in f.location]
