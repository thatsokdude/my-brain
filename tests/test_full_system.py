"""Tests for companion, observations, feedback, doctor/hygiene, capture, bridge, hooks, MCP, Web Studio, and installer."""

import io
import json
import threading
import urllib.request
import zipfile
from pathlib import Path

from my_brain.bridge import connect_project, disconnect_project, resolve_vault_from_cwd
from my_brain.capture import capture_item
from my_brain.cli import main as cli_main
from my_brain.companion import bootstrap_companion, checkpoint, compact_companion, set_session_goal
from my_brain.hooks import handle_hook
from my_brain.hygiene import audit_memory, doctor, generate_moc, lint_vault, recap, selftest, triage_vault
from my_brain.installer import backup_vault, install_vault, rollback_vault
from my_brain.mcp_server import MyBrainMCPServer
from my_brain.notes import note_create
from my_brain.observations import LearningQueue, NoteUsageStore, ObservationLedger
from my_brain.sync import SyncEngine
from my_brain.web import build_web_server


def test_companion_observations_feedback_and_hygiene(tmp_path: Path):
    vault = tmp_path / "vault"
    state = tmp_path / "state"
    vault.mkdir()
    eng = SyncEngine(vault, state)

    comp = bootstrap_companion(vault, lang="fa")
    assert len(comp["created"]) == 5

    # Checkpoint + companion compaction
    for i in range(4):
        checkpoint(eng, summary=f"Session handoff #{i}", next_steps=[f"Next {i}"], session="s1")
    cmp_res = compact_companion(eng, keep_sections=2)
    assert len(cmp_res["moved"]) >= 1

    # Session goal
    assert set_session_goal(state, "s1", "Finish tests")["goal"] == "Finish tests"
    assert set_session_goal(state, "s1", None)["goal"] == "Finish tests"
    assert set_session_goal(state, "s1", "")["cleared"] is True

    # Consent-first observations ledger
    ledger = ObservationLedger(state)
    added = ledger.add(obs_type="tendency", text="Prefers concise explanations", quote="Keep it short please")
    obs = added["observation"]
    approved = ledger.approve(eng, obs["id"], obs["confirm"])
    assert approved["status"] == "approved"
    assert (vault / approved["observation"]["source"]).is_file()

    # Learning queue
    lq = LearningQueue(state)
    lq.stage(title="BM25 tuning", summary="k1=1.5 works well")
    assert len(lq.list_items()) == 1
    assert lq.clear()["removed"] == 1

    # Feedback & flagged notes
    note_create(eng, "notes/alpha.md", "# Alpha Guide\n\nLinks to [[Beta]] and [[MissingNote]].", metadata={"id": "alpha", "review_at": "2020-01-01"})
    note_create(eng, "notes/beta.md", "# Beta Guide\n\nOverview of beta component.", metadata={"id": "beta"})
    usage = NoteUsageStore(state)
    usage.record_feedback(eng, "alpha", "stale")
    assert len(usage.flagged_notes(eng)) == 1
    assert usage.version_warning(eng.store.get_record("alpha")) == "stale"

    # Doctor, Lint, MOC, Audit, Triage, Recap, Selftest
    doc = doctor(eng)
    assert 0 <= doc["score"] <= 100
    assert doc["review"]["due_count"] >= 1
    lint = lint_vault(eng)
    assert lint["broken_link_count"] == 1
    moc = generate_moc(eng)
    assert (vault / moc["source"]).is_file()
    aud = audit_memory(eng)
    assert aud["advisory_only"] is True
    tri = triage_vault(eng)
    assert tri["review"]["due_total"] >= 1
    rec = recap(eng, days=7)
    assert rec["count"] >= 4
    st = selftest(eng)
    assert st["total"] >= 1 and st["pass_rate"] > 0.5


def test_capture_docx_bridge_and_hooks(tmp_path: Path):
    vault = tmp_path / "vault"
    state = tmp_path / "state"
    vault.mkdir()
    eng = SyncEngine(vault, state)
    bootstrap_companion(vault, lang="en")
    note_create(eng, "notes/deploy.md", "# Deployment Guide\n\nDeploy via GitHub Actions on tag push.")

    # Create a tiny synthetic .docx file and capture it (zero-dep extraction!)
    docx_file = tmp_path / "brief.docx"
    with zipfile.ZipFile(docx_file, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Quarterly roadmap priority is multilingual search.</w:t></w:r></w:p></w:body></w:document>",
        )
    cap = capture_item(eng, title="Q4 Brief", file_path=docx_file, tags=["roadmap"])
    assert (vault / cap["source"]).is_file()
    assert "multilingual search" in (vault / cap["source"]).read_text(encoding="utf-8")

    # Global Bridge (Gate)
    ext_repo = tmp_path / "my-app"
    ext_repo.mkdir()
    conn = connect_project(project_dir=ext_repo, vault_root=vault, project_name="my-app")
    assert conn["status"] == "connected"
    found_v, found_p = resolve_vault_from_cwd(ext_repo)
    assert found_v == vault.resolve() and found_p == "my-app"
    disconnect_project(ext_repo)

    # Universal Lifecycle Hooks
    h_start = handle_hook(eng, harness="claude", event="SessionStart", payload={"session_id": "s-hook"})
    assert "hookSpecificOutput" in h_start
    h_prompt = handle_hook(
        eng,
        harness="claude",
        event="UserPromptSubmit",
        payload={"session_id": "s-hook", "prompt": "No, that's wrong, check Deployment Guide on GitHub Actions"},
    )
    assert "hookSpecificOutput" in h_prompt
    handle_hook(eng, harness="claude", event="PostToolUse", payload={"session_id": "s-hook", "tool_name": "Edit"})
    h_stop = handle_hook(eng, harness="claude", event="Stop", payload={"session_id": "s-hook"})
    assert "work receipt" in h_stop["hookSpecificOutput"]["additionalContext"]


def test_native_mcp_server_and_web_studio(tmp_path: Path):
    vault = tmp_path / "vault"
    state = tmp_path / "state"
    vault.mkdir()
    eng = SyncEngine(vault, state)
    bootstrap_companion(vault, lang="tr")
    note_create(eng, "notes/stack.md", "# Stack\n\nBackend uses Python 3.11 and SQLite.")

    # MCP JSON-RPC 2.0 round-trip over stdio
    server = MyBrainMCPServer(eng)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "brain_search", "arguments": {"query": "Python SQLite"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list", "params": {}},
        {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "brain://companion/Core.md"}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "brain_doctor", "arguments": {}}},
    ]
    inp = io.BytesIO("".join(json.dumps(r) + "\n" for r in requests).encode("utf-8"))
    out = io.BytesIO()
    server.serve_stdio(stdin=inp, stdout=out)
    responses = [json.loads(line) for line in out.getvalue().decode("utf-8").splitlines() if line.strip()]
    assert len(responses) == 6
    assert responses[0]["result"]["serverInfo"]["name"] == "my-brain"
    assert len(responses[1]["result"]["tools"]) == 12
    search_payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert len(search_payload["records"]) == 1
    assert len(responses[3]["result"]["resources"]) == 5
    assert "Temel Profil" in responses[4]["result"]["contents"][0]["text"]
    doc_payload = json.loads(responses[5]["result"]["content"][0]["text"])
    assert doc_payload["score"] >= 80

    # Web Studio HTTP smoke test (including RTL Persian switch & read-only enforcement)
    httpd = build_web_server(eng, host="127.0.0.1", port=0, lang="fa", read_only=True, idle_minutes=0)
    port = httpd.server_address[1]
    t_srv = threading.Thread(target=httpd.serve_forever, daemon=True)
    t_srv.start()
    try:
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
        assert 'dir="rtl"' in html and "My Brain Studio" in html
        ov = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview").read().decode("utf-8"))
        assert ov["read_only"] is True
        sr = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/search?q=Python").read().decode("utf-8"))
        assert len(sr["records"]) == 1
        gr = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/graph").read().decode("utf-8"))
        assert len(gr["nodes"]) >= 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_installer_plan_rollback_backup_and_cli_e2e(tmp_path: Path):
    vault = tmp_path / "my-vault"
    state = tmp_path / "my-state"
    vault.mkdir()
    # Pre-existing user note must NEVER be touched
    user_note = vault / "my-personal-note.md"
    user_note.write_text("# Keep Me\n\nImportant personal memory.\n", encoding="utf-8")

    # 1. Dry-run plan touches zero files
    plan = install_vault(vault, lang="en", state_dir=state, plan_only=True)
    assert plan["status"] == "plan"
    assert not (vault / "brain.py").exists()

    # 2. Real install wires all clients, 5 skills, companion, MCP, and brain.py
    inst = install_vault(vault, lang="en", state_dir=state)
    assert inst["status"] == "installed"
    assert (vault / "brain.py").is_file()
    assert (vault / ".mcp.json").is_file()
    assert (vault / ".claude" / "settings.json").is_file()
    assert (vault / ".codex" / "hooks.json").is_file()
    assert (vault / ".antigravity" / "hooks.json").is_file()
    assert (vault / ".cursor" / "rules" / "my-brain.mdc").is_file()
    assert (vault / ".agents" / "skills" / "my-brain" / "SKILL.md").is_file()
    assert (vault / "knowledge" / "Glossary.md").is_file()
    assert user_note.read_text(encoding="utf-8").startswith("# Keep Me")

    # 3. Clean ZIP backup
    bkp = backup_vault(vault, output=tmp_path / "backup.zip")
    assert Path(bkp["archive"]).is_file()
    assert bkp["files_included"] >= 6

    # 4. CLI checkup in multiple languages
    assert cli_main(["--vault", str(vault), "--state", str(state), "--lang", "en", "--human", "doctor"]) == 0
    assert cli_main(["--vault", str(vault), "--state", str(state), "--lang", "tr", "--human", "doctor"]) == 0
    assert cli_main(["--vault", str(vault), "--state", str(state), "--lang", "fa", "--human", "doctor"]) == 0
    assert cli_main(["--human", "languages"]) == 0

    # 5. Rollback removes managed files while preserving 100% of user notes
    rb = rollback_vault(vault, state_dir=state)
    assert rb["status"] == "rolled_back"
    assert user_note.is_file()
    assert not (vault / "brain.py").exists()
