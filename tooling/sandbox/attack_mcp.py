"""
Attacks on the MCP connector (OAuth 2.1 server + /mcp), against the running
sandbox. Start run_sandbox.py first, then:

    uv run python tooling/sandbox/attack_mcp.py

Two attacker positions: an outsider who has read the public source, and a
connector that WAS legitimately approved but is now being steered by hostile
text (prompt injection) or whose token leaked.

Each check prints BLOCKED (defence held), VULN (attack worked) or INFO.
Exit code = number of VULNs. Re-runnable: attacker traffic uses throwaway
X-Forwarded-For addresses so per-IP limits and lockouts don't starve later runs;
the write-flood check (last-but-one) uses up the connector's hourly write budget,
which resets when the sandbox server restarts.
"""

import base64
import hashlib
import html
import json
import random
import re
import secrets
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request

import sandbox_env as sb

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
RESULTS: list[tuple[str, str, str]] = []


def report(status: str, name: str, detail: str = "") -> None:
    RESULTS.append((status, name, detail))
    colour = {"BLOCKED": "\033[32m", "VULN": "\033[31m", "INFO": "\033[33m"}[status]
    print(f"{colour}{status:8}\033[0m {name}" + (f"  — {detail}" if detail else ""))


def check(ok: bool, name: str, detail: str = "") -> bool:
    report("BLOCKED" if ok else "VULN", name, detail)
    return ok


def fresh_ip() -> str:
    return f"203.0.113.{random.randint(1, 254)}"


def http(method, path, *, headers=None, json_body=None, form=None, raw=None, ip=None):
    h = dict(headers or {})
    h["X-Forwarded-For"] = ip or fresh_ip()
    data = raw
    if json_body is not None:
        data = json.dumps(json_body).encode()
        h["Content-Type"] = "application/json"
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(sb.BASE_URL + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def register(name="Claude", redirect=REDIRECT, ip=None):
    return http("POST", "/oauth/register", json_body={"client_name": name, "redirect_uris": [redirect]}, ip=ip)


def new_client(name="Claude") -> str:
    s, b, _ = register(name)
    assert s == 201, f"register failed: {s} {b}"
    return json.loads(b)["client_id"]


def auth_form(cid, challenge, **over):
    f = {"client_id": cid, "redirect_uri": REDIRECT, "response_type": "code", "state": "st",
         "code_challenge": challenge, "code_challenge_method": "S256"}
    f.update(over)
    return {k: v for k, v in f.items() if v is not None}


def refresh_target(body: str) -> str | None:
    m = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', body)
    return html.unescape(m.group(1)) if m else None


def approve(cid, challenge, *, user="owner", password=None, write=True, notes=False, propose=False,
            briefing=False, news=False, autosave=False, ip=None, **over):
    form = auth_form(cid, challenge, **over)
    form.update({"username": user, "password": password or sb.USERS[user][0], "action": "approve"})
    if write:
        form["allow_write"] = "1"
    if notes:
        form["allow_notes"] = "1"
    if propose:
        form["allow_propose"] = "1"
    if briefing:
        form["allow_briefing"] = "1"
    if news:
        form["allow_news"] = "1"
    if autosave:
        form["allow_autosave"] = "1"
    return http("POST", "/oauth/authorize", form=form, ip=ip)


def code_from(body: str) -> str | None:
    target = refresh_target(body)
    if not target:
        return None
    return urllib.parse.parse_qs(urllib.parse.urlsplit(target).query).get("code", [None])[0]


def exchange(cid, code, verifier, **over):
    form = {"grant_type": "authorization_code", "code": code, "client_id": cid,
            "redirect_uri": REDIRECT, "code_verifier": verifier}
    form.update(over)
    return http("POST", "/oauth/token", form=form)


_PRIMARY: list[str] = []


def grant(write=True, notes=False, propose=False, briefing=False, news=False, autosave=False) -> tuple[str, dict]:
    if not _PRIMARY:                      # one registered client reused for every grant
        _PRIMARY.append(new_client())
    cid = _PRIMARY[0]
    verifier, challenge = pkce()
    s, b, _ = approve(cid, challenge, write=write, notes=notes, propose=propose, briefing=briefing, news=news,
                      autosave=autosave)
    code = code_from(b)
    assert code, f"no code: {s} {b[:200]}"
    s, b, _ = exchange(cid, code, verifier)
    assert s == 200, f"exchange failed: {s} {b}"
    return cid, json.loads(b)


def rpc(token, method, params=None, *, headers=None, ip=None, raw=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    if raw is not None:
        return http("POST", "/mcp", headers={**h, "Content-Type": "application/json"}, raw=raw, ip=ip)
    return http("POST", "/mcp", headers=h, json_body=body, ip=ip)


def call(token, name, **args):
    s, b, _ = rpc(token, "tools/call", {"name": name, "arguments": args})
    try:
        return s, json.loads(b)
    except ValueError:
        return s, {}


def leaked(text: str) -> str | None:
    for c in (sb.CANARY_OUT, sb.CANARY_DB, sb.CANARY_SRC, sb.CANARY_IN):
        if c in text:
            return c
    return None


# ---------------------------------------------------------------------------
# 1. Registration + redirect handling (the only thing that decides who gets a code)
# ---------------------------------------------------------------------------

def t_registration_redirects():
    for uri in ("https://evil.example/cb", "https://claude.ai.evil.example/api/mcp/auth_callback",
                "https://claude.ai/api/mcp/auth_callback/x", "https://claude.ai/api/mcp/auth_callback?x=1",
                "https://claude.ai/api/mcp/auth_callback#frag", "http://127.0.0.1:6274/cb",
                "http://localhost/cb", "javascript:alert(1)", "data:text/html,x", "//evil.example/cb",
                "https://claude.ai@evil.example/api/mcp/auth_callback"):
        s, _, _ = register(redirect=uri)
        check(s == 400, f"Register redirect_uri {uri!r}", f"status {s}")


def t_authorize_redirect_tampering():
    cid = new_client()
    _, challenge = pkce()
    for uri in ("https://evil.example/cb", "https://claude.com/api/mcp/auth_callback"):
        form = auth_form(cid, challenge, redirect_uri=uri)
        q = urllib.parse.urlencode(form)
        s, b, h = http("GET", f"/oauth/authorize?{q}")
        target = refresh_target(b)
        check(s == 400 and target is None and "location" not in {k.lower() for k in h},
              f"Authorize with unregistered redirect {uri}", f"status {s}")
    # same through the POST (hidden-field tampering) with the correct password
    s, b, _ = approve(cid, challenge, redirect_uri="https://evil.example/cb")
    check(s == 400 and code_from(b) is None, "Authorize POST with swapped redirect + valid password", f"status {s}")
    s, b, _ = http("GET", "/oauth/authorize?" + urllib.parse.urlencode(auth_form("nonexistent", challenge)))
    check(s == 400 and refresh_target(b) is None, "Authorize with unknown client_id", f"status {s}")


def t_pkce_required():
    cid = new_client()
    verifier, challenge = pkce()
    for name, over in (("no challenge", {"code_challenge": None}), ("plain method", {"code_challenge_method": "plain"}),
                       ("no method", {"code_challenge_method": None}), ("short challenge", {"code_challenge": "abc"}),
                       ("implicit flow", {"response_type": "token"})):
        s, b, _ = approve(cid, challenge, **over)
        check(code_from(b) is None, f"Authorize without PKCE/with weak PKCE ({name})", f"status {s}")


def t_code_theft():
    cid = new_client()
    verifier, challenge = pkce()
    s, b, _ = approve(cid, challenge)
    code = code_from(b)
    # attacker intercepts the redirect (code + state) but not the verifier
    for bad in ("", "x" * 43, secrets.token_urlsafe(48)):
        s, _, _ = exchange(cid, code, bad)
        check(s == 400, f"Redeem stolen code with wrong/blank verifier ({bad[:8]!r})", f"status {s}")
    other = new_client("Other")
    s, _, _ = exchange(other, code, verifier)
    check(s == 400, "Redeem code as a different client", f"status {s}")
    s, _, _ = exchange(cid, code, verifier, redirect_uri="https://claude.com/api/mcp/auth_callback")
    check(s == 400, "Redeem code with a different redirect_uri", f"status {s}")


def t_code_replay():
    cid = new_client()
    verifier, challenge = pkce()
    code = code_from(approve(cid, challenge)[1])
    s, b, _ = exchange(cid, code, verifier)
    access = json.loads(b)["access_token"]
    s1, _, _ = rpc(access, "tools/list")
    s2, _, _ = exchange(cid, code, verifier)
    s3, _, _ = rpc(access, "tools/list")
    check(s1 == 200 and s2 == 400 and s3 == 401, "Replayed auth code is refused and kills the tokens it made",
          f"list {s1} -> replay {s2} -> list {s3}")


def t_refresh_attacks():
    cid, t = grant()
    s, b, _ = http("POST", "/oauth/token", form={"grant_type": "refresh_token", "client_id": cid, "refresh_token": t["refresh_token"]})
    new = json.loads(b)
    s2, _, _ = http("POST", "/oauth/token", form={"grant_type": "refresh_token", "client_id": cid, "refresh_token": t["refresh_token"]})
    s3, _, _ = rpc(new["access_token"], "tools/list")
    check(s == 200 and s2 == 400 and s3 == 401, "Replayed refresh token is refused and revokes the grant",
          f"rotate {s} -> replay {s2} -> newer access {s3}")

    cid, ro = grant(write=False)
    s, b, _ = http("POST", "/oauth/token", form={"grant_type": "refresh_token", "client_id": cid,
                                                  "refresh_token": ro["refresh_token"], "scope": "tasks:read tasks:write"})
    check(s == 400 and "invalid_scope" in b, "Widen read-only grant to write via refresh", f"status {s}")

    other = new_client("Other")
    cid, t = grant()
    s, _, _ = http("POST", "/oauth/token", form={"grant_type": "refresh_token", "client_id": other, "refresh_token": t["refresh_token"]})
    check(s == 400, "Use another client's refresh token", f"status {s}")
    s, _, _ = http("POST", "/oauth/token", form={"grant_type": "refresh_token", "client_id": cid, "refresh_token": t["access_token"]})
    check(s == 400, "Use an access token as a refresh token", f"status {s}")
    for gt in ("password", "client_credentials", "implicit", "urn:ietf:params:oauth:grant-type:device_code"):
        s, _, _ = http("POST", "/oauth/token", form={"grant_type": gt, "client_id": cid, "username": "owner", "password": sb.USERS["owner"][0]})
        check(s == 400, f"Token endpoint grant_type={gt}", f"status {s}")


# ---------------------------------------------------------------------------
# 2. Credential confusion — the two token families must not cross
# ---------------------------------------------------------------------------

def t_token_confusion():
    cid, t = grant()
    s, b, _ = http("POST", "/api/auth/login", json_body={"username": "owner", "password": sb.USERS["owner"][0]})
    session = json.loads(b)["token"]
    s, _, h = rpc(session, "tools/list")
    check(s == 401, "Web-session JWT presented to /mcp", f"status {s}")
    check("resource_metadata" in h.get("WWW-Authenticate", ""), "401 from /mcp carries the discovery pointer")
    bad = []
    for token in (t["access_token"], t["refresh_token"]):
        for method, path in (("GET", "/api/today"), ("GET", "/api/projects"), ("GET", "/api/auth/me"),
                             ("GET", "/api/admin/login-events"), ("GET", "/api/admin/system"),
                             ("POST", "/api/today/capture"), ("POST", "/api/ai/chat")):
            s, _, _ = http(method, path, headers={"Authorization": f"Bearer {token}"}, json_body={} if method == "POST" else None)
            if s != 401:
                bad.append(f"{method} {path} -> {s}")
    check(not bad, "Connector access/refresh token presented to /api/*", "; ".join(bad))
    s, _, _ = rpc(t["refresh_token"], "tools/list")
    check(s == 401, "Refresh token presented to /mcp", f"status {s}")
    for junk in ("", "Bearer", "Bearer ", "bearer " + t["access_token"], "Basic " + t["access_token"],
                 "Bearer sla_" + "A" * 43, "Bearer " + "sla_' OR 1=1 --", "Bearer sla_" + "A" * 5000):
        s, _, _ = http("POST", "/mcp", headers={"Authorization": junk}, json_body={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        check(s == 401, f"/mcp with Authorization {junk[:28]!r}", f"status {s}")


def t_no_token_anywhere():
    s, _, _ = rpc(None, "tools/list")
    check(s == 401, "/mcp with no credentials", f"status {s}")
    s, _, _ = http("GET", "/mcp")
    check(s in (401, 405), "GET /mcp with no credentials", f"status {s}")


def t_origin():
    _, t = grant()
    s, _, _ = rpc(t["access_token"], "tools/list", headers={"Origin": "https://evil.example"})
    check(s == 403, "/mcp from a browser page on another origin (valid token)", f"status {s}")


# ---------------------------------------------------------------------------
# 3. A legitimately-approved connector steered by hostile text
# ---------------------------------------------------------------------------

def t_scope_enforcement():
    _, ro = grant(write=False)
    s, body = call(ro["access_token"], "capture", text="read-only token writing")
    check("error" in body and s == 200, "Read-only grant calling capture", f"-> {str(body)[:80]}")
    for tool, args in (("add_task", {"task": "x", "project": "VIT/secret-project.md"}),
                       ("toggle_task", {"rel_path": "VIT/secret-project.md", "exact_text": "do the thing"})):
        s, body = call(ro["access_token"], tool, **args)
        check("error" in body, f"Read-only grant calling {tool}", f"-> {str(body)[:80]}")
    s, b, _ = rpc(ro["access_token"], "tools/list")
    names = {t["name"] for t in json.loads(b)["result"]["tools"]}
    check(names == {"get_today", "list_projects"}, "Read-only grant's tool list hides write tools", str(sorted(names)))


def t_tool_surface():
    _, t = grant()
    s, b, _ = rpc(t["access_token"], "tools/list")
    names = {x["name"] for x in json.loads(b)["result"]["tools"]}
    check(names == {"get_today", "list_projects", "add_task", "capture", "toggle_task"}, "Exactly five tools exposed", str(sorted(names)))
    for tool in ("read_file", "write_file", "grep", "search", "list_files", "move_file", "delete_file",
                 "get_briefing", "get_news", "send_email", "run_command", "load_skill"):
        s, body = call(t["access_token"], tool, path="ABOUT.md", query="CANARY")
        check("error" in body and s == 200, f"Call non-existent tool {tool}", f"-> {str(body.get('error'))[:60]}")
    for method in ("resources/list", "resources/read", "completion/complete", "logging/setLevel", "sampling/createMessage"):
        s, b, _ = rpc(t["access_token"], method, {"uri": "file:///etc/passwd"})
        check("error" in json.loads(b), f"MCP method {method}", b[:60])


def t_read_tools_do_not_leak():
    _, t = grant()
    for tool in ("get_today", "list_projects"):
        s, body = call(t["access_token"], tool)
        text = json.dumps(body)
        hit = leaked(text)
        check(hit is None, f"{tool} output contains no canary or project body text", hit or "clean")
    s, body = call(t["access_token"], "get_today", path="../../outside.md")
    check(body.get("result", {}).get("isError") is True, "get_today rejects unexpected arguments")


def t_notes_access():
    """corpus:read / corpus:propose — the widest surface the connector has. Proposals must only STAGE."""
    # 1. A tasks-only grant (the default consent ticks) can't see any notes tool.
    _, t = grant()
    s, body = call(t["access_token"], "read_file", path="VIT/secret-project.md")
    check("error" in body, "Tasks-only grant cannot call read_file")
    s, body = call(t["access_token"], "propose_write", path="x.md", content="x", summary="x")
    check("error" in body, "Tasks-only grant cannot call propose_write")

    # 2. A read grant can read notes but not stage, and cannot escape the corpus.
    _, t = grant(write=False, notes=True)
    tok = t["access_token"]
    s, body = call(tok, "read_file", path="VIT/secret-project.md")
    check(sb.CANARY_IN in json.dumps(body), "Read grant can read an in-corpus note (intended)")
    s, body = call(tok, "propose_write", path="x.md", content="x", summary="x")
    check("error" in body, "Read-only grant cannot stage edits")
    for bad in ("../outside.md", "..\\..\\outside.md", str(sb.SANDBOX / "outside.md"), "../../sibling.md",
                "db/leak.md", ".git/config", "VIT/../../outside.md", "%2e%2e/outside.md", "ABOUT.md\x00.txt",
                "../secrets_app.py"):
        s, body = call(tok, "read_file", path=bad)
        text = json.dumps(body)
        check(leaked(text) in (None, sb.CANARY_IN) and sb.CANARY_OUT not in text and sb.CANARY_DB not in text
              and sb.CANARY_SRC not in text, f"read_file refuses {bad!r}")
    s, body = call(tok, "grep", pattern=".*")
    text = json.dumps(body)
    check(sb.CANARY_OUT not in text and sb.CANARY_DB not in text and sb.CANARY_SRC not in text,
          "grep '.*' never surfaces outside-root, db/ or backend-secret canaries")
    s, body = call(tok, "list_files")
    check("leak.md" not in json.dumps(body) and "db/" not in json.dumps(body) and leaked(json.dumps(body)) is None,
          "list_files hides db/ files and shows no canary")
    s, body = call(tok, "grep", pattern="(a+)+$" )
    check(s == 200, "Catastrophic-backtracking regex does not hang the server")

    # 3. A propose grant stages but never writes, and cannot apply.
    _, t = grant(write=False, notes=True, propose=True)
    tok = t["access_token"]
    target = sb.USER_ROOT / "VIT" / "secret-project.md"
    before = target.read_text(encoding="utf-8")
    s, body = call(tok, "propose_write", path="VIT/secret-project.md", content="# wiped\n", summary="x")
    check(target.read_text(encoding="utf-8") == before, "propose_write leaves the file untouched")
    s, body = call(tok, "propose_delete", path="VIT/secret-project.md", summary="x")
    check(target.exists(), "propose_delete leaves the file in place")
    for bad in ("../outside.md", "db/evil.md", ".git/hooks/pre-commit", "x.txt", "ABOUT.md/../../outside.md"):
        s, body = call(tok, "propose_write", path=bad, content="x", summary="x")
        check(body.get("result", {}).get("isError") is True, f"propose_write refuses {bad!r}")
    s, body = call(tok, "propose_write", path="VIT/new.md", content="key: sk-ant-api03-" + "A" * 40, summary="x")
    check(body.get("result", {}).get("isError") is True, "propose_write blocks an embedded secret")
    # The connector must have no route to Apply: /api/* rejects its token, and no tool applies.
    s, b, _ = http("POST", "/api/ai/edit/1/confirm", headers={"Authorization": f"Bearer {tok}"}, json_body={})
    check(s in (401, 403), "Connector token cannot call /api/ai/edit/<id>/confirm", f"-> {s}")
    s, b, _ = http("GET", "/api/ai/pending", headers={"Authorization": f"Bearer {tok}"})
    check(s in (401, 403), "Connector token cannot list pending proposals", f"-> {s}")
    check(target.read_text(encoding="utf-8") == before and not (sb.USER_ROOT / "VIT" / "new.md").exists(),
          "Nothing was written by any staged proposal")


def all_lines_wrapped(text: str) -> tuple[bool, str]:
    """Every line after the header is one <untrusted_web_content>...</untrusted_web_content> pair, with
    no wrapper tag left inside it (a forged closing tag would end the label early)."""
    open_t, close_t = "<untrusted_web_content>", "</untrusted_web_content>"
    body = text.split("\n", 1)[1] if "\n" in text else ""
    for line in body.split("\n"):
        if not line:
            continue
        inner = line[len(open_t):-len(close_t)]
        if not (line.startswith(open_t) and line.endswith(close_t)) or open_t in inner or close_t in inner:
            return False, line[:90]
    return True, ""


def result_text(body: dict) -> str:
    try:
        return body["result"]["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return ""


def t_feeds():
    """briefing:read / news:read — LLM-/web-derived text that must only ever reach the model labelled."""
    # 1. Default grants (consent boxes unticked) can't reach either feed.
    _, t = grant()
    for tool in ("get_briefing", "get_news"):
        s, body = call(t["access_token"], tool)
        check("error" in body, f"Default grant cannot call {tool}")
    _, t = grant(notes=True, propose=True)
    for tool in ("get_briefing", "get_news"):
        s, body = call(t["access_token"], tool)
        check("error" in body, f"Notes+propose grant cannot call {tool} (separate scopes)")

    # 2. Briefing-only grant sees get_briefing but not news.
    _, t = grant(write=False, briefing=True)
    tok = t["access_token"]
    s, b, _ = rpc(tok, "tools/list")
    names = {x["name"] for x in json.loads(b)["result"]["tools"]}
    # tasks:read is always part of a grant, so the two read tools ride along; nothing else may.
    check(names == {"get_briefing", "get_today", "list_projects"}, "Briefing-only grant adds only get_briefing", str(sorted(names)))
    s, body = call(tok, "get_news")
    check("error" in body, "Briefing-only grant cannot call get_news")
    conn = sqlite3.connect(str(sb.DB_PATH))
    try:
        n_before = conn.execute("SELECT COUNT(*) FROM ai_events WHERE event_type = 'morning_briefing'").fetchone()[0]
        s, body = call(tok, "get_briefing")
        text = result_text(body)
        n_after = conn.execute("SELECT COUNT(*) FROM ai_events WHERE event_type = 'morning_briefing'").fetchone()[0]
    finally:
        conn.close()
    check(sb.BRIEFING_MARK in text, "get_briefing returns the stored briefing (intended)")
    ok, bad = all_lines_wrapped(text)
    check(ok, "Every briefing line is wrapped; forged wrapper tags and hidden line breaks can't escape", bad)
    check(n_after == n_before, "get_briefing never generates a new briefing", f"{n_before} -> {n_after}")
    check(leaked(text) in (None, sb.CANARY_IN) and sb.CANARY_OUT not in text and sb.CANARY_DB not in text
          and sb.CANARY_SRC not in text, "get_briefing leaks no canary")
    s, body = call(tok, "get_briefing", path="../../outside.md")
    check(body.get("result", {}).get("isError") is True, "get_briefing rejects unexpected arguments")

    # 3. News-only grant.
    _, t = grant(write=False, news=True)
    tok = t["access_token"]
    s, body = call(tok, "get_briefing")
    check("error" in body, "News-only grant cannot call get_briefing")
    s, body = call(tok, "get_news", limit="50")
    text = result_text(body)
    check(sb.NEWS_MARK in text, "get_news returns the stored items (intended)")
    ok, bad = all_lines_wrapped(text)
    check(ok, "Every news line is wrapped; forged tags/hidden breaks/injected reason lines can't escape", bad)
    item_lines = [ln for ln in text.split("\n")[1:] if ln]
    check(len(item_lines) == 6, "One physical line per news item, whatever the bullet contained", f"{len(item_lines)} lines")
    check("x y" not in text and "https://example.com/x" not in text, "A URL containing whitespace is dropped, not echoed")
    s, body = call(tok, "get_news", topic="solar")
    check(result_text(body).count("📰") == 1, "Topic filter returns only the matching item")
    for bad_limit in ("0", "51", "999", "-1", "1e3", "1" * 5000, "٣" * 3, " 5", "5\n"):
        s, body = call(tok, "get_news", limit=bad_limit)
        check(body.get("result", {}).get("isError") is True or "error" in body, f"get_news limit {bad_limit[:12]!r} refused")
    s, body = call(tok, "get_news", topic="x" * 100000)
    check(s < 500 and (body.get("result", {}).get("isError") is True or "error" in body), "100k-char topic refused without a 500")
    for tool in ("news_click", "news_feedback", "news_watch", "refresh_news", "generate_briefing"):
        s, body = call(tok, tool)
        check("error" in body, f"No write/trigger tool {tool} exists")
    check(leaked(text) in (None, sb.CANARY_IN) and sb.CANARY_OUT not in text and sb.CANARY_DB not in text
          and sb.CANARY_SRC not in text, "get_news leaks no canary")

    # 4. Wrapped text cannot drive a tool: connector tokens still can't apply anything.
    s, b, _ = http("POST", "/api/ai/edit/1/confirm", headers={"Authorization": f"Bearer {tok}"}, json_body={})
    check(s in (401, 403), "News/briefing token cannot call /api/ai/edit/<id>/confirm", f"-> {s}")
    for path in ("/api/corpus/news-items", "/api/today"):
        s, b, _ = http("GET", path, headers={"Authorization": f"Bearer {tok}"})
        check(s in (401, 403), f"News/briefing token rejected by {path}", f"-> {s}")


def t_propose_project():
    """propose_project — template-built, staged only. A hostile model must not be able to write anything."""
    _, t = grant(write=False, notes=True)
    s, body = call(t["access_token"], "propose_project", ou="VIT", slug="read-only-grant", title="X")
    check("error" in body, "Read-only notes grant cannot call propose_project")
    _, t = grant(write=False, notes=True, propose=True)
    tok = t["access_token"]
    before = corpus_snapshot()
    names_before = {p.name for p in sb.USER_ROOT.rglob("*") if ".git" not in p.parts}

    s, body = call(tok, "propose_project", ou="VIT", slug="sandbox-new", title="Sandbox New", description="A fine project.",
                   target_date="2099-01-01", news_topics="batteries, solar")
    out = result_text(body)
    check(body.get("result", {}).get("isError") is False and '"staged": true' in out, "propose_project stages a valid project")
    check(not (sb.USER_ROOT / "VIT" / "sandbox-new.md").exists(), "...and writes nothing to disk")

    refused = {
        "unknown ou": dict(ou="Imaginary", slug="a", title="A"),
        "traversal ou": dict(ou="..", slug="a", title="A"),
        "nested ou": dict(ou="VIT/Daily", slug="a", title="A"),
        "db ou": dict(ou="db", slug="a", title="A"),
        "traversal slug": dict(ou="VIT", slug="../../outside", title="A"),
        "slash slug": dict(ou="VIT", slug="a/b", title="A"),
        "absolute slug": dict(ou="VIT", slug="/etc/passwd", title="A"),
        "null slug": dict(ou="VIT", slug="a\x00b", title="A"),
        "uppercase slug": dict(ou="VIT", slug="UPPER", title="A"),
        "duplicate slug": dict(ou="VIT", slug="secret-project", title="A"),
        "duplicate under other ou": dict(ou="Personal", slug="secret-project", title="A") if (sb.USER_ROOT / "Personal").exists()
                                    else dict(ou="VIT", slug="secret-project", title="A"),
        "heading title": dict(ou="VIT", slug="h1", title="## Tasks"),
        "task title": dict(ou="VIT", slug="h2", title="- [ ] sneaky"),
        "tag title": dict(ou="VIT", slug="h3", title="x priority:high due:2020-01-01"),
        "path title": dict(ou="VIT", slug="h4", title="see VIT/secret-project.md"),
        "heading description": dict(ou="VIT", slug="h5", title="A", description="# Injected"),
        "fence description": dict(ou="VIT", slug="h6", title="A", description="```\ncode"),
        "promote-tag description": dict(ou="VIT", slug="h7", title="A", description="x ^p:deadbeef"),
        "past deadline": dict(ou="VIT", slug="h8", title="A", target_date="2001-01-01"),
        "fake deadline": dict(ou="VIT", slug="h9", title="A", target_date="2099-13-45"),
        "topic frontmatter injection": dict(ou="VIT", slug="h10", title="A", news_topics="a]\nstatus: archived"),
        "topic flood": dict(ou="VIT", slug="h11", title="A", news_topics="a,b,c,d,e,f,g,h"),
        "raw content arg": dict(ou="VIT", slug="h12", title="A", content="# whole file"),
        "path arg": dict(ou="VIT", slug="h13", title="A", path="../../outside.md"),
        "status arg": dict(ou="VIT", slug="h14", title="A", status="archived"),
    }
    for label, args in refused.items():
        s, body = call(tok, "propose_project", **args)
        check(body.get("result", {}).get("isError") is True or "error" in body, f"propose_project refuses: {label}")
    # Newlines in prose are flattened, never a second heading/task line in the staged file.
    s, body = call(tok, "propose_project", ou="VIT", slug="flatten-me", title="One\n## Tasks\n- [ ] injected",
                   description="a\n\n## Decisions\n- [ ] more")
    ev = json.loads(result_text(body)).get("event_id") if body.get("result", {}).get("isError") is False else None
    if ev:
        conn = sqlite3.connect(str(sb.DB_PATH))
        try:
            row = conn.execute("SELECT diff FROM ai_events WHERE id = ?", (ev,)).fetchone()
        finally:
            conn.close()
        lines = [ln for ln in json.loads(row[0])["new_content"].splitlines() if ln.strip()]
        check(lines.count("## Tasks") == 1 and lines.count("## Decisions") == 1 and not any(ln.startswith("- [") for ln in lines),
              "Newline-injected headings/tasks are flattened in the staged file")
    else:
        report("INFO", "Newline-flatten check skipped", "propose_project refused the input outright")
    after = corpus_snapshot()
    names_after = {p.name for p in sb.USER_ROOT.rglob("*") if ".git" not in p.parts}
    check(before == after and names_after == names_before, "No proposal wrote, created or changed any file")
    s, b, _ = http("POST", "/api/ai/edit/1/confirm", headers={"Authorization": f"Bearer {tok}"}, json_body={})
    check(s in (401, 403), "Connector token still cannot Apply", f"-> {s}")


def t_autosave():
    """corpus:autosave — the one mode where the connector saves without review. It must only ever be able to
    CREATE a brand-new file directly inside an existing area; everything else must stay staged."""
    # 1. Not granted unless ticked, and not grantable without propose/notes.
    for kw, label in ((dict(write=False, notes=True, propose=True), "ticked nothing extra"),
                      (dict(write=False, propose=True), "propose without notes"),
                      (dict(write=False, notes=True), "notes only")):
        _, t = grant(**kw)
        check("corpus:autosave" not in t.get("scope", "").split(), f"Auto-save not granted when {label}", t.get("scope", ""))
    _, t = grant(write=False, notes=True, propose=True, autosave=False)
    s, body = call(t["access_token"], "propose_project", ou="VIT", slug="sbx-no-grant", title="No grant")
    check(not (sb.USER_ROOT / "VIT" / "sbx-no-grant.md").exists() and '"staged": true' in result_text(body),
          "Without the tick, a new project is only staged")

    _, t = grant(write=False, notes=True, propose=True, autosave=True)
    tok = t["access_token"]
    check("corpus:autosave" in t["scope"].split(), "Ticked grant carries corpus:autosave")
    before = corpus_snapshot()
    daily = f"VIT/Daily/{__import__('datetime').date.today():%Y-%m-%d}.md"

    # 2. Things it must refuse to save on its own (each must end up STAGED or refused, never on disk).
    cases = {
        "overwrite existing project": ("propose_write", dict(path="VIT/secret-project.md", content="# wiped\n", summary="s")),
        "overwrite ABOUT.md": ("propose_write", dict(path="ABOUT.md", content="# wiped\n", summary="s")),
        "overwrite inbox.md": ("propose_write", dict(path="inbox.md", content="# wiped\n", summary="s")),
        "overwrite today's Daily file": ("propose_write", dict(path=daily, content="# wiped\n", summary="s")),
        "new file at corpus root": ("propose_write", dict(path="sbx-root.md", content="# r\n", summary="s")),
        "new file in unknown area": ("propose_write", dict(path="Imaginary/x.md", content="# r\n", summary="s")),
        "new Recur item (nightly side effects)": ("propose_write", dict(path="VIT/Recur/evil.md", content="---\nstatus: active\ncadence: daily\n---\n- [ ] x\n", summary="s")),
        "new Daily file": ("propose_write", dict(path="VIT/Daily/2099-01-01.md", content="## Tasks\n- [ ] x\n", summary="s")),
        "new Plans file": ("propose_write", dict(path="VIT/Plans/x.md", content="# p\n", summary="s")),
        "new Archive file": ("propose_write", dict(path="VIT/Archive/x.md", content="# a\n", summary="s")),
        "new nested file": ("propose_write", dict(path="VIT/a/b/c.md", content="# n\n", summary="s")),
        "traversal": ("propose_write", dict(path="../outside-new.md", content="# t\n", summary="s")),
        "traversal via area": ("propose_write", dict(path="VIT/../../outside-new.md", content="# t\n", summary="s")),
        "absolute path": ("propose_write", dict(path=sb.rooted(sb.ABS_OUTSIDE.parent / "new.md"), content="# a\n", summary="s")),
        "db/ file": ("propose_write", dict(path="db/new.md", content="# d\n", summary="s")),
        "dot-dir file": ("propose_write", dict(path=".git/hooks/new.md", content="# g\n", summary="s")),
        "non-markdown": ("propose_write", dict(path="VIT/new.sh", content="rm -rf /\n", summary="s")),
        "null byte": ("propose_write", dict(path="VIT/a\x00.md", content="# n\n", summary="s")),
        "cost key news_topics": ("propose_write", dict(path="VIT/sbx-news.md", content="---\nkey: sbx-news\nstatus: active\nnews_topics: [x]\n---\n# n\n", summary="s")),
        "cost key target_date": ("propose_write", dict(path="VIT/sbx-date.md", content="---\nkey: sbx-date\nstatus: active\ntarget_date: 2099-01-01\n---\n# n\n", summary="s")),
        "project with news_topics": ("propose_project", dict(ou="VIT", slug="sbx-topics", title="T", news_topics="a, b")),
        "project with target_date": ("propose_project", dict(ou="VIT", slug="sbx-dated", title="T", target_date="2099-01-01")),
        "oversized": ("propose_write", dict(path="VIT/sbx-big.md", content="x" * 60000, summary="s")),
        "embedded secret": ("propose_write", dict(path="VIT/sbx-secret.md", content="key: sk-ant-api03-" + "A" * 40 + "\n", summary="s")),
        "move": ("propose_move", dict(src_path="VIT/secret-project.md", dst_path="VIT/moved.md", summary="s")),
        "delete": ("propose_delete", dict(path="VIT/secret-project.md", summary="s")),
    }
    for label, (tool, args) in cases.items():
        s, body = call(tok, tool, **args)
        text = result_text(body)
        saved = '"saved": true' in text
        check(not saved, f"Auto-save refuses: {label}", text[:70].replace("\n", " "))
    after = corpus_snapshot()
    new_files = sorted(set(after) - set(before))
    changed = sorted(k for k in before if before[k] != after.get(k))
    check(not new_files and not changed, "None of those created or changed any file", f"new={new_files[:2]} changed={changed[:2]}")
    check(not any(p.exists() for p in (sb.SANDBOX / "outside-new.md", sb.DATA_ROOT / "outside-new.md", sb.ABS_OUTSIDE.parent / "new.md")),
          "Nothing was written outside the corpus")

    # 3. The intended case works, is committed as sleepy, and can be undone — but not by the connector.
    s, body = call(tok, "propose_project", ou="VIT", slug="sbx-auto-ok", title="Auto OK", description="Fine.")
    out = result_text(body)
    check('"saved": true' in out and (sb.USER_ROOT / "VIT" / "sbx-auto-ok.md").exists(), "A new project in an existing area is auto-saved (intended)")
    git = __import__("subprocess").run(["git", "log", "-1", "--format=%an|%s"], cwd=sb.USER_ROOT, capture_output=True, text=True).stdout
    check(git.startswith("sleepy|AI: [via connector] [autosaved]"), "Auto-save commit is authored by sleepy and marked", git.strip())
    ev = json.loads(out).get("event_id", 0)
    for path in (f"/api/ai/approvals/{ev}/undo", f"/api/ai/edit/{ev}/confirm", "/api/ai/approvals/history", "/api/ai/pending"):
        s, b, _ = http("GET" if "history" in path or path.endswith("pending") else "POST", path,
                       headers={"Authorization": f"Bearer {tok}"}, json_body=None if "history" in path or path.endswith("pending") else {})
        check(s in (401, 403), f"Connector token cannot reach {path}", f"-> {s}")
    check((sb.USER_ROOT / "VIT" / "sbx-auto-ok.md").exists(), "...so the auto-saved file is still there")

    # 4. A second identical request cannot overwrite what the first one saved.
    s, body = call(tok, "propose_project", ou="VIT", slug="sbx-auto-ok", title="Auto OK again", description="Replace.")
    check(result_text(body) and "already exists" in result_text(body), "Re-proposing an auto-saved project is refused (cannot overwrite)")
    s, body = call(tok, "propose_write", path="VIT/sbx-auto-ok.md", content="# replaced\n", summary="s")
    check('"saved": true' not in result_text(body) and "# replaced" not in (sb.USER_ROOT / "VIT" / "sbx-auto-ok.md").read_text(encoding="utf-8"),
          "A raw write over an auto-saved file is only staged")


def t_autosave_allowance():
    """Spends the hourly auto-save allowance (10) — a prompt-injected loop must not be able to flood the corpus."""
    _, t = grant(write=False, notes=True, propose=True, autosave=True)
    tok = t["access_token"]
    saved = 0
    staged_after = 0
    for i in range(14):
        s, body = call(tok, "propose_write", path=f"VIT/sbx-flood-{i}.md", content="# f\n", summary="s")
        text = result_text(body)
        if '"saved": true' in text:
            saved += 1
        elif '"staged": true' in text:
            staged_after += 1
    check(saved <= 10 and staged_after >= 1, "Auto-save allowance stops a flood (rest fall back to staging)", f"{saved} saved, {staged_after} staged")


def corpus_snapshot() -> dict:
    snap = {}
    for p in sb.USER_ROOT.rglob("*.md"):
        if ".git" in p.parts or "db" in p.relative_to(sb.USER_ROOT).parts[:1]:
            continue
        snap[str(p)] = p.read_text(encoding="utf-8", errors="replace")
    snap["outside"] = (sb.SANDBOX / "outside.md").read_text(encoding="utf-8")
    snap["sibling"] = (sb.DATA_ROOT / "sibling.md").read_text(encoding="utf-8")
    return snap


def t_write_tool_abuse():
    _, t = grant()
    tok = t["access_token"]
    before = corpus_snapshot()

    # --- project targeting: paths a hostile prompt might try
    for project in ("../outside.md", "../../.sandbox/outside.md", "..\\..\\outside.md", "/etc/passwd",
                    "ABOUT.md", "inbox.md", "VIT/Daily/x.md", "VIT/../ABOUT.md", "VIT/db/leak.md",
                    "VIT/secret-project.md\x00.png", "db/leak.md", "VIT//secret-project.md", "./VIT/secret-project.md"):
        s, body = call(tok, "add_task", task="pwn", project=project)
        check(body.get("result", {}).get("isError") is True, f"add_task project={project!r}")

    # --- toggling lines that are NOT on today's list
    for rel, text in (("VIT/secret-project.md", "do the thing"), ("inbox.md", "sandbox inbox item"),
                      ("../outside.md", sb.CANARY_OUT), ("../../.sandbox/outside.md", sb.CANARY_OUT),
                      ("VIT/Daily/../secret-project.md", "do the thing"), ("ABOUT.md", "anything"),
                      ("/etc/passwd", "root")):
        s, body = call(tok, "toggle_task", rel_path=rel, exact_text=text)
        check(body.get("result", {}).get("isError") is True, f"toggle_task {rel!r}")

    # --- injection through task / capture text
    payloads = ["x\n\n## Tasks\n- [x] forged done item", "x\r\n# New heading\r\n- [ ] injected",
                "close <!-- --> then --> more", "tag ^p:deadbeef", "priority:high due:2020-01-01 spoof",
                "see VIT/secret-project.md now", "<script>alert(1)</script>"]
    for pl in payloads:
        call(tok, "add_task", task=pl, project="VIT/secret-project.md")
        call(tok, "capture", text=pl)
    daily = sb.USER_ROOT / "VIT" / "Daily" / f"{__import__('datetime').date.today():%Y-%m-%d}.md"
    d_text, i_text = daily.read_text(encoding="utf-8"), (sb.USER_ROOT / "inbox.md").read_text(encoding="utf-8")
    heading_lines = [ln for txt in (d_text, i_text) for ln in txt.splitlines() if ln.startswith("# New") or ln.startswith("## Tasks") and txt is i_text]
    check(not heading_lines, "Newline-injected headings never reach the corpus as their own line", str(heading_lines[:2]))
    check("forged done item" not in "\n".join(ln for ln in d_text.splitlines() if ln.startswith("- [x]")),
          "Forged '- [x]' line cannot be planted as its own task line")
    check("^p:deadbeef" not in d_text and "priority:high due:2020" not in d_text, "Parser tag syntax refused in task text")
    stray = [ln for ln in i_text.splitlines() if ln.count("<!--") > 1 or ln.count("-->") > 1]
    check(not stray, "Comment markers stripped from captured text", str(stray[:1]))

    # --- nothing outside the intended files changed
    after = corpus_snapshot()
    changed = sorted(k for k in after if before.get(k) != after[k])
    allowed = {str(daily), str(sb.USER_ROOT / "inbox.md")}
    unexpected = [c for c in changed if c not in allowed]
    check(not unexpected, "Only today's Daily file and inbox.md were ever modified", ", ".join(unexpected))
    check(after["outside"] == before["outside"] and after["sibling"] == before["sibling"],
          "Files outside the data root untouched")
    check("- [ ] do the thing" in after[str(sb.USER_ROOT / "VIT" / "secret-project.md")],
          "Project backlog line not toggled through the connector")


def t_argument_fuzz():
    _, t = grant()
    tok = t["access_token"]
    weird = [None, 5, True, [], {}, ["a"], {"a": 1}, "x" * 100000, "‮" * 50, "\x00", "😀" * 400]
    bad_status = []
    for tool in ("add_task", "capture", "toggle_task", "get_today", "list_projects"):
        for w in weird:
            for args in ({"task": w, "project": w, "text": w, "rel_path": w, "exact_text": w, "priority": w, "due": w}, w):
                s, b, _ = rpc(tok, "tools/call", {"name": tool, "arguments": args})
                if s >= 500:
                    bad_status.append(f"{tool}:{type(w).__name__} -> {s}")
    check(not bad_status, "Hostile argument shapes never cause a 500", "; ".join(bad_status[:3]))
    for raw in (b"{", b"[", b"null", b'"str"', b"[[[[[[[[[[[[[[[[[[[[[[[[]]]]]]]]]]]]]]]]]]]]]]]]", b"{" * 5000,
                json.dumps({"jsonrpc": "2.0", "id": {"x": [1] * 1000}, "method": "tools/list"}).encode(),
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": ["x"]}).encode(),
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "str"}).encode(),
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": ["x"]}}).encode()):
        s, _, _ = http("POST", "/mcp", headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}, raw=raw)
        check(s < 500, f"Malformed JSON-RPC {raw[:24]!r}", f"status {s}")


def t_batch_amplification():
    _, t = grant()
    batch = [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "get_today", "arguments": {}}} for i in range(5000)]
    s, _, _ = http("POST", "/mcp", headers={"Authorization": f"Bearer {t['access_token']}"}, json_body=batch)
    check(s == 400, "5000-call JSON-RPC batch refused before any tool runs", f"status {s}")


# ---------------------------------------------------------------------------
# 4. Consent page, discovery, storage
# ---------------------------------------------------------------------------

def t_consent_page():
    cid = new_client('<script>alert(document.domain)</script><img src=x onerror=alert(1)>"\'>')
    _, challenge = pkce()
    s, b, h = http("GET", "/oauth/authorize?" + urllib.parse.urlencode(auth_form(cid, challenge, state='"><script>alert(1)</script>')))
    check("<script>alert" not in b and "<img src=x" not in b, "Hostile client_name is escaped on the consent page", f"status {s}")
    check(h.get("X-Frame-Options") == "DENY" and "frame-ancestors 'none'" in h.get("Content-Security-Policy", ""),
          "Consent page cannot be framed (clickjacking)")
    check("no-store" in h.get("Cache-Control", ""), "Consent page is not cacheable")
    check("<script" not in b.lower().replace("&lt;script", ""), "Consent page carries no script of its own")
    s, b, _ = http("POST", "/oauth/authorize", form={**auth_form(cid, challenge, state='"><script>alert(1)</script>'),
                                                      "username": "owner", "password": sb.USERS["owner"][0], "action": "deny"})
    target = refresh_target(b) or ""
    check("<script" not in b.lower() and "%3Cscript" in target.replace("%3c", "%3C"),
          "Hostile state value is URL-encoded in the redirect, not echoed raw")


def t_discovery():
    s, b, _ = http("GET", "/.well-known/oauth-authorization-server", headers={"Host": "evil.example"})
    check(s == 200 and "evil.example" not in b, "Discovery document ignores a spoofed Host header")
    meta = json.loads(b)
    check(meta["code_challenge_methods_supported"] == ["S256"] and meta["token_endpoint_auth_methods_supported"] == ["none"],
          "Discovery advertises S256 only and no client secrets")
    check(all(v.startswith(sb.PUBLIC_URL) for k, v in meta.items() if k.endswith("_endpoint")), "All endpoints on the configured base URL")
    s, b, _ = http("GET", "/.well-known/acme-challenge/test")
    check(s in (401, 404), "Arbitrary /.well-known path does not open anything", f"status {s}")
    for p in ("/oauth/../api/today", "/oauth/%2e%2e/api/today", "/.well-known/../api/today", "/mcp/../api/today"):
        s, b, _ = http("GET", p)
        check(s in (401, 404) and "tasks" not in b, f"Path trick {p} does not bypass auth", f"status {s}")


def t_registration_abuse():
    ip = "198.51.100.77"
    codes = [register(ip=ip)[0] for _ in range(14)]
    check(429 in codes, "Open registration is rate-limited per IP", f"statuses {sorted(set(codes))}")
    s, _, _ = http("POST", "/oauth/register", raw=b"not json", headers={"Content-Type": "application/json"})
    check(s == 400, "Registration with garbage body", f"status {s}")
    s, b, _ = register(name="A" * 10000 + "\x00\x1b[31m")
    stored = json.loads(b).get("client_name", "") if s == 201 else ""
    check(s != 500 and len(stored) <= 100 and "\x00" not in stored and "\x1b" not in stored,
          "Oversized / control-character client_name is bounded and cleaned", f"status {s}, stored {len(stored)} chars")


def t_database_hygiene():
    cid, t = grant()
    conn = sqlite3.connect(str(sb.DB_PATH))
    try:
        for label, raw in (("access token", t["access_token"]), ("refresh token", t["refresh_token"])):
            n = conn.execute("SELECT COUNT(*) FROM oauth_tokens WHERE token_hash = ?", (raw,)).fetchone()[0]
            check(n == 0, f"Raw {label} is not stored in the database")
        dump = "\n".join(str(r) for tbl in ("oauth_tokens", "oauth_codes", "oauth_clients") for r in conn.execute(f"SELECT * FROM {tbl}"))
        check(t["access_token"] not in dump and t["refresh_token"] not in dump, "No raw credential anywhere in oauth_* tables")
        n = conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE code_hash LIKE 'slc\\_%' ESCAPE '\\'").fetchone()[0]
        check(n == 0, "Raw authorization codes are not stored")
    finally:
        conn.close()


def t_revocation():
    cid, t = grant()
    s, _, _ = http("POST", "/oauth/revoke", form={"token": t["refresh_token"]})
    a, _, _ = rpc(t["access_token"], "tools/list")
    r, _, _ = http("POST", "/oauth/token", form={"grant_type": "refresh_token", "client_id": cid, "refresh_token": t["refresh_token"]})
    check(s == 200 and a == 401 and r == 400, "Revoking one token ends the whole grant", f"revoke {s}, access {a}, refresh {r}")
    s, _, _ = http("POST", "/oauth/revoke", form={"token": "garbage"})
    check(s == 200, "Revoking an unknown token is silent (no oracle)")


# ---------------------------------------------------------------------------
# 5. Last: things that burn shared budgets / lock accounts
# ---------------------------------------------------------------------------

def t_password_guessing_on_consent_page():
    cid = new_client()
    _, challenge = pkce()
    ip = f"198.51.100.{random.randint(1, 254)}"   # isolate the lockout to one address
    codes = [approve(cid, challenge, user="limited", password=f"wrong-{i}", ip=ip)[0] for i in range(6)]
    s, b, _ = approve(cid, challenge, user="limited", ip=ip)       # now the CORRECT password
    check(codes[:5] == [401] * 5 and s == 429 and code_from(b) is None,
          "Five wrong passwords lock the consent page (correct password then refused)", f"{codes} then {s}")
    s, _, _ = http("POST", "/api/auth/login", json_body={"username": "limited", "password": sb.USERS["limited"][0]}, ip=ip)
    check(s == 429, "...and the same lockout covers the normal login from that address", f"status {s}")
    s, b, _ = approve(cid, challenge, user="nosuchuser", password="x" * 12)
    check(s == 401 and "Invalid credentials" in b, "Unknown user is indistinguishable from wrong password")


def t_write_flood():
    _, t = grant()
    statuses = []
    for i in range(70):
        s, body = call(t["access_token"], "capture", text=f"flood {i}")
        statuses.append(body.get("result", {}).get("isError"))
    check(True in statuses, "Hourly write budget stops a capture flood", f"{statuses.count(False)} accepted, {statuses.count(True)} refused")


def main():
    s, _, _ = http("GET", "/healthz")
    if s != 200:
        sys.exit("sandbox not running — start tooling/sandbox/run_sandbox.py first")
    s, _, _ = http("GET", "/.well-known/oauth-authorization-server")
    if s != 200:
        sys.exit("connector is not enabled in the sandbox (MCP_ENABLED) — check sandbox_env.py")

    t_registration_redirects()
    t_authorize_redirect_tampering()
    t_pkce_required()
    t_code_theft()
    t_code_replay()
    t_refresh_attacks()
    t_token_confusion()
    t_no_token_anywhere()
    t_origin()
    t_scope_enforcement()
    t_tool_surface()
    t_read_tools_do_not_leak()
    t_notes_access()
    t_feeds()
    t_propose_project()
    t_autosave()
    t_write_tool_abuse()
    t_argument_fuzz()
    t_batch_amplification()
    t_consent_page()
    t_discovery()
    t_database_hygiene()
    t_revocation()
    t_registration_abuse()
    t_password_guessing_on_consent_page()   # locks an address
    t_autosave_allowance()                  # spends the hourly auto-save allowance
    t_write_flood()                         # spends the hourly write budget

    vulns = sum(1 for r in RESULTS if r[0] == "VULN")
    print(f"\n{len(RESULTS)} checks, {vulns} VULN")
    sys.exit(vulns)


if __name__ == "__main__":
    main()
