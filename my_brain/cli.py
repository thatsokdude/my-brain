"""Unified multilingual CLI for My Brain (`my-brain` and vault-local `brain.py`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from my_brain import __version__
from my_brain.bridge import connect_project, disconnect_project, list_bridges, resolve_vault_from_cwd, set_default_vault
from my_brain.capture import capture_item, run_ingest_server
from my_brain.clients import ALL_CLIENTS
from my_brain.companion import checkpoint, compact_companion, set_session_goal
from my_brain.hooks import handle_hook
from my_brain.hygiene import audit_memory, doctor, generate_moc, lint_vault, recap, selftest, triage_vault
from my_brain.i18n import detect_language, list_languages, normalize_lang, t
from my_brain.installer import backup_vault, install_vault, rollback_vault
from my_brain.locking import atomic_write_text, ensure_private_dir
from my_brain.mcp_server import MyBrainMCPServer
from my_brain.notes import WriteLog, note_create, note_edit, note_read, session_undo
from my_brain.observations import LearningQueue, NoteUsageStore, ObservationLedger
from my_brain.store import StoreError, resolve_state_dir
from my_brain.sync import SyncEngine
from my_brain.web import build_web_server


def _resolve_vault(explicit: str | None) -> tuple[Path, str | None]:
    if explicit:
        return Path(explicit).expanduser().resolve(), None
    env_v = os.environ.get("MY_BRAIN_VAULT")
    if env_v:
        return Path(env_v).expanduser().resolve(), None
    found, proj = resolve_vault_from_cwd(Path.cwd())
    if found is not None:
        return found, proj
    return Path.cwd().resolve(), None


def _safe_print(text: str, *, file: Any = None) -> None:
    stream = file if file is not None else sys.stdout
    try:
        print(text, file=stream)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, file=stream)


def _emit(payload: Any, *, human: bool, human_lines: list[str] | None = None) -> None:
    if human and human_lines is not None:
        _safe_print("\n".join(human_lines))
    else:
        _safe_print(json.dumps(payload, ensure_ascii=False, indent=2))


def _load_json_input(file_path: str | None) -> dict[str, Any]:
    if file_path:
        raw = Path(file_path).read_text(encoding="utf-8-sig")
    else:
        raw = sys.stdin.read()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise StoreError("JSON input must be an object")
    return data


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="my-brain",
        description="My Brain — Local-first, multilingual AI second brain (Obsidian + MCP + Multi-Agent Hooks).",
    )
    p.add_argument("--version", action="version", version=f"my-brain {__version__}")
    p.add_argument("--vault", default=None, help="Path to the Markdown brain vault (defaults to cwd or bridged vault)")
    p.add_argument("--state", default=None, help="Override external local SQLite state directory")
    p.add_argument("--lang", default=None, help="Display language code (en, tr, fa, ar, es, fr, de, zh, ja, ru)")
    p.add_argument("--human", action="store_true", help="Format output for humans in the active language")
    p.add_argument("--json", dest="force_json", action="store_true", help="Force JSON output")

    sub = p.add_subparsers(dest="command")

    # install / rollback / backup
    inst = sub.add_parser("install", help="Install or safely upgrade My Brain into a vault")
    inst.add_argument("--clients", default=",".join(ALL_CLIENTS), help="Comma-separated client list")
    inst.add_argument("--plan", action="store_true", help="Dry-run plan without modifying any files")
    inst.add_argument("--force", action="store_true", help="Overwrite manually edited managed files")
    inst.add_argument("--rebind-state", action="store_true", help="Rebind existing state DB to a moved vault")

    sub.add_parser("rollback", help="Roll back the latest managed installation snapshot (preserves user notes)")

    bkp = sub.add_parser("backup", help="Create a clean ZIP backup of vault notes (excludes state and secrets)")
    bkp.add_argument("--output", default=None, help="Output .zip path outside vault")
    bkp.add_argument("--include-secrets", action="store_true", help="Include files flagged by secret scanner")

    # Core store & sync
    sub.add_parser("init", help="Initialize external SQLite index bound to the vault")

    sp = sub.add_parser("sync", help="Synchronize Markdown vault sources into the local SQLite index")
    sp.add_argument("--full", action="store_true", help="Force full rescan of all notes")

    ctx = sub.add_parser("context", help="Retrieve source-backed multilingual context")
    ctx.add_argument("query", nargs="?", default="", help="Search query in any language")
    ctx.add_argument("--also", default=None, help="Optional alternate query wording (e.g. another language)")
    ctx.add_argument("--project", default=None)
    ctx.add_argument("--audience", default="internal", choices=("public", "internal"))
    ctx.add_argument("--status", action="append", dest="statuses")
    ctx.add_argument("--limit", type=int, default=5)
    ctx.add_argument("--budget-chars", type=int, default=8000)
    ctx.add_argument("--strict", action="store_true", help="Heading-aware passage retrieval")
    ctx.add_argument("--near-name", action="store_true", help="Enable single-candidate typo/near-name matching")
    ctx.add_argument("--no-sync", action="store_true", help="Query existing index without syncing first")
    ctx.add_argument("--no-glossary", action="store_true", help="Disable Glossary.md synonym expansion")
    ctx.add_argument("--harness", default="cli")
    ctx.add_argument("--file", default=None, help="Read query parameters from JSON file")

    snap = sub.add_parser("snapshot", help="Return active tasks, recent notes, and latest receipts")
    snap.add_argument("--project", default=None)
    snap.add_argument("--limit", type=int, default=5)
    snap.add_argument("--budget-chars", type=int, default=6000)

    # Notes
    nr = sub.add_parser("note-read", help="Read a human Markdown note and its exact byte SHA-256")
    nr.add_argument("source", help="Vault-relative note path")

    nc = sub.add_parser("note-create", help="Create a new Markdown note without overwriting")
    nc.add_argument("source", nargs="?", default=None)
    nc.add_argument("--text", default=None)
    nc.add_argument("--title", default=None)
    nc.add_argument("--kind", default="note")
    nc.add_argument("--project", default=None)
    nc.add_argument("--visibility", default="internal", choices=("public", "internal", "private"))
    nc.add_argument("--review-at", default=None)
    nc.add_argument("--idempotency-key", default=None)
    nc.add_argument("--evidence-ref", action="append", dest="evidence_refs")
    nc.add_argument("--session", default=None)
    nc.add_argument("--file", default=None)

    ne = sub.add_parser("note-edit", help="Edit an existing note safely using its expected SHA-256")
    ne.add_argument("source", nargs="?", default=None)
    ne.add_argument("--expected-sha256", default=None)
    ne.add_argument("--content", default=None)
    ne.add_argument("--old", default=None)
    ne.add_argument("--new", default=None)
    ne.add_argument("--idempotency-key", default=None)
    ne.add_argument("--evidence-ref", action="append", dest="evidence_refs")
    ne.add_argument("--session", default=None)
    ne.add_argument("--file", default=None)

    # Tasks
    tc = sub.add_parser("task-create", help="Create an explicit tracked task")
    tc.add_argument("--id", required=True)
    tc.add_argument("--title", required=True)
    tc.add_argument("--body", default="")
    tc.add_argument("--source", default=None)
    tc.add_argument("--project", default=None)
    tc.add_argument("--status", default="active")
    tc.add_argument("--priority", default=None)
    tc.add_argument("--due-at", default=None)
    tc.add_argument("--strict", action="store_true", help="Enable strict completion contract")
    tc.add_argument("--criterion", default=None, help="Strict completion criterion")
    tc.add_argument("--evidence-ref", action="append", dest="evidence_refs")

    tu = sub.add_parser("task-update", help="Update a task with optimistic revision check")
    tu.add_argument("id", nargs="?", default=None)
    tu.add_argument("--expected-revision", type=int, default=None)
    tu.add_argument("--status", default=None)
    tu.add_argument("--title", default=None)
    tu.add_argument("--project", default=None)
    tu.add_argument("--priority", default=None)
    tu.add_argument("--due-at", default=None)
    tu.add_argument("--strict", action="store_true")
    tu.add_argument("--criterion", default=None)
    tu.add_argument("--evidence-ref", action="append", dest="evidence_refs")
    tu.add_argument("--file", default=None)

    # Receipts & History
    rc = sub.add_parser("receipt", help="Record an idempotent source-linked work receipt")
    rc.add_argument("--event-id", default=None)
    rc.add_argument("--summary", default=None)
    rc.add_argument("--summary-file", default=None)
    rc.add_argument("--ref", action="append", dest="refs")
    rc.add_argument("--link", action="append", dest="links")
    rc.add_argument("--harness", default="cli")
    rc.add_argument("--session", default=None)
    rc.add_argument("--file", default=None)

    rf = sub.add_parser("receipt-forget", help="Preview or logically forget a receipt with a tombstone marker")
    rf.add_argument("--event-id", default=None)
    rf.add_argument("--hash", dest="receipt_hash", default=None)
    rf.add_argument("--apply", action="store_true")

    hist = sub.add_parser("history", help="Inspect ordered revision snapshots for a record ID")
    hist.add_argument("record_id")
    hist.add_argument("--audience", default="internal", choices=("public", "internal"))

    sw = sub.add_parser("session-writes", help="List notes written by a session or sessions that wrote a note")
    sw.add_argument("--session", default=None)
    sw.add_argument("--source", default=None)

    su = sub.add_parser("session-undo", help="Preview or apply restoration of a session's note edits")
    su.add_argument("--session", required=True)
    su.add_argument("--apply", action="store_true")

    # Companion, checkpoints, goals, compaction
    cp = sub.add_parser("checkpoint", help="Record a unified session checkpoint handoff + receipt")
    cp.add_argument("--summary", required=True)
    cp.add_argument("--next", action="append", dest="next_steps")
    cp.add_argument("--ref", action="append", dest="refs")
    cp.add_argument("--session", default=None)
    cp.add_argument("--harness", default="cli")
    cp.add_argument("--dry-run", action="store_true")

    gl = sub.add_parser("goal", help="Get, set, or clear this session's local goal")
    gl.add_argument("--session", default="default")
    gl.add_argument("--set", dest="set_goal", default=None)
    gl.add_argument("--clear", action="store_true")

    cc = sub.add_parser("companion-compact", help="Archive older Last-Session/Threads sections losslessly")
    cc.add_argument("--keep", type=int, default=5)
    cc.add_argument("--dry-run", action="store_true")

    sc = sub.add_parser("state-compact", help="Prune old event snapshots and VACUUM local SQLite index")
    sc.add_argument("--dry-run", action="store_true")

    # Observations, Learning, Feedback
    obs = sub.add_parser("observation", help="Stage, list, approve, or reject user observations")
    obs_sub = obs.add_subparsers(dest="obs_cmd", required=True)
    oa = obs_sub.add_parser("add")
    oa.add_argument("--type", required=True, choices=("tendency", "reaction", "correction"))
    oa.add_argument("--text", required=True)
    oa.add_argument("--quote", required=True)
    oa.add_argument("--session", default="cli")
    ol = obs_sub.add_parser("list")
    ol.add_argument("--all", action="store_true", dest="include_all")
    oap = obs_sub.add_parser("approve")
    oap.add_argument("id")
    oap.add_argument("--confirm", required=True)
    orj = obs_sub.add_parser("reject")
    orj.add_argument("id")
    orj.add_argument("--reason", required=True)

    lrn = sub.add_parser("learn", help="Stage, list, or clear learning candidates")
    lrn_sub = lrn.add_subparsers(dest="learn_cmd", required=True)
    ls = lrn_sub.add_parser("stage")
    ls.add_argument("--title", required=True)
    ls.add_argument("--summary", required=True)
    ls.add_argument("--project", default=None)
    lrn_sub.add_parser("list")
    lc = lrn_sub.add_parser("clear")
    lc.add_argument("--id", default=None)

    fb = sub.add_parser("feedback", help="Record ok/wrong/stale feedback for a note or list flagged notes")
    fb.add_argument("target", nargs="?", default=None)
    fb.add_argument("verdict", nargs="?", default=None, choices=("ok", "wrong", "stale"))
    fb.add_argument("--list", action="store_true", dest="list_flagged")

    # Hygiene & Diagnostics
    sub.add_parser("doctor", help="Run a comprehensive My Brain health checkup (0-100 score)")
    sub.add_parser("lint", help="Check vault Markdown notes for broken wikilinks and orphans")

    moc = sub.add_parser("moc", help="Generate or update an Obsidian Map of Content note")
    moc.add_argument("--output", default="knowledge/MOC.md")
    moc.add_argument("--project", default=None)

    aud = sub.add_parser("audit", help="Read-only memory audit for overlaps and status contradictions")
    aud.add_argument("source", nargs="?", default=None)

    tri = sub.add_parser("triage", help="Weekly knowledge digest and due review_at notes")
    tri.add_argument("--digest-days", type=int, default=7)

    rec = sub.add_parser("recap", help="Dated activity recap over work receipts")
    rec.add_argument("--days", type=int, default=7)
    rec.add_argument("--limit", type=int, default=20)
    rec.add_argument("--since", default=None)
    rec.add_argument("--until", default=None)

    st = sub.add_parser("selftest", help="Run read-only retrieval quality self-test")
    st.add_argument("--questions", default=None)
    st.add_argument("--limit", type=int, default=3)
    st.add_argument("--budget-chars", type=int, default=8000)

    # Capture & Ingest Server
    cap = sub.add_parser("capture", help="Quickly capture text, a URL, or a file (.docx/.md/.txt) into 000-Inbox/")
    cap.add_argument("text", nargs="?", default="")
    cap.add_argument("--url", default=None)
    cap.add_argument("--title", default=None)
    cap.add_argument("--file", dest="file_path", default=None)
    cap.add_argument("--project", default=None)
    cap.add_argument("--tag", action="append", dest="tags")

    ing = sub.add_parser("ingest-server", help="Start local-first HTTP POST /capture server for mobile shortcuts")
    ing.add_argument("--host", default="127.0.0.1")
    ing.add_argument("--port", type=int, default=8765)
    ing.add_argument("--token", default=None)

    # Global Bridge / Gate
    gate = sub.add_parser("gate", help="Connect external project repos to your central My Brain vault")
    gate_sub = gate.add_subparsers(dest="gate_cmd", required=True)
    gc = gate_sub.add_parser("connect")
    gc.add_argument("--dir", dest="project_dir", default=".")
    gc.add_argument("--project", default=None)
    gd = gate_sub.add_parser("disconnect")
    gd.add_argument("--dir", dest="project_dir", default=".")
    gate_sub.add_parser("list")
    gate_sub.add_parser("default")

    # Universal Hook Runner
    hk = sub.add_parser("hook", help="Handle an AI agent lifecycle hook event from stdin")
    hk.add_argument("--harness", required=True)
    hk.add_argument("--event", required=True)
    hk.add_argument("--project", default=None)

    # Native MCP Server
    sub.add_parser("mcp", help="Run the zero-dependency native stdio MCP server")

    # Web Studio
    web = sub.add_parser("web", help="Launch the local Multilingual & RTL Web Studio")
    web.add_argument("action", nargs="?", default="open", choices=("open",))
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8787)
    web.add_argument("--read-only", action="store_true")
    web.add_argument("--idle-minutes", type=int, default=30)

    # Preferences & Languages
    pref = sub.add_parser("preferences", help="View or update vault preferences (language, mode, excluded dirs)")
    pref.add_argument("--set-lang", default=None)
    pref.add_argument("--mode", default=None, choices=("normal", "economic", "manual"))
    pref.add_argument("--exclude-dir", default=None)

    sub.add_parser("languages", help="List all supported built-in languages")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    if args.command == "languages":
        langs = list_languages()
        _emit(
            {"languages": langs},
            human=args.human and not args.force_json,
            human_lines=[f"{l['code']:4s}  {l['native']:12s} ({l['name']}, {l['dir'].upper()})" for l in langs],
        )
        return 0

    vault_root, bridged_project = _resolve_vault(args.vault)
    state_arg = Path(args.state).expanduser().resolve() if args.state else None
    resolved_state = resolve_state_dir(vault_root, state_arg) if args.command not in ("gate",) else state_arg
    lang = detect_language(args.lang, vault_root=vault_root, state_dir=resolved_state)
    human = bool(args.human and not args.force_json)

    try:
        if args.command == "install":
            clients = [c.strip() for c in args.clients.split(",") if c.strip()]
            res = install_vault(
                vault_root,
                lang=lang,
                clients=clients,
                state_dir=state_arg,
                plan_only=args.plan,
                force=args.force,
                rebind_state=args.rebind_state,
            )
            key = "cli.install.plan" if args.plan else "cli.install.ok"
            _emit(
                res,
                human=human,
                human_lines=[
                    t(key, lang, vault=res["vault"], language=res["language"], clients=len(res["clients"])),
                    f"Clients: {', '.join(res['clients'])}",
                    f"Skills: {', '.join(res['skills'])}",
                ],
            )
            return 0

        if args.command == "rollback":
            res = rollback_vault(vault_root, state_dir=state_arg)
            _emit(res, human=human, human_lines=[t("cli.rollback.ok", lang, snapshot=res["snapshot"])])
            return 0

        if args.command == "backup":
            out = Path(args.output).expanduser().resolve() if args.output else None
            res = backup_vault(vault_root, output=out, skip_secrets=not args.include_secrets)
            _emit(res, human=human, human_lines=[f"Backup created: {res['archive']} ({res['files_included']} files, sha256: {res['sha256'][:16]}...)"])
            return 0

        if args.command == "gate":
            if args.gate_cmd == "connect":
                res = connect_project(
                    project_dir=Path(args.project_dir),
                    vault_root=Path(args.vault).expanduser().resolve() if args.vault else None,
                    project_name=args.project,
                )
                _emit(res, human=human, human_lines=[t("cli.bridge.ok", lang, project=res["project"], vault=res["vault"])])
            elif args.gate_cmd == "disconnect":
                res = disconnect_project(Path(args.project_dir))
                _emit(res, human=human, human_lines=[f"Disconnected {res['project_dir']}"])
            elif args.gate_cmd == "default":
                res = set_default_vault(vault_root)
                _emit(res, human=human, human_lines=[f"Default vault set: {res['default_vault']}"])
            else:
                res = list_bridges()
                _emit(res, human=human, human_lines=[f"Default vault: {res.get('default_vault')}", f"Connected projects: {len(res.get('projects') or {})}"])
            return 0

        engine = SyncEngine(vault_root, state_arg, create=(args.command != "doctor"))

        if args.command == "init":
            res = engine.store.init()
            _emit(res, human=human, human_lines=[t("cli.init.ok", lang, vault=res["vault"], state=res["state"])])
            return 0

        if args.command == "sync":
            res = engine.sync(full=args.full)
            _emit(
                res,
                human=human,
                human_lines=[
                    t(
                        "cli.sync.ok",
                        lang,
                        status=res["status"],
                        indexed=res["indexed"],
                        updated=res["updated"],
                        deleted=res["deleted"],
                        warnings=res["warning_count"],
                    )
                ],
            )
            return 0

        if args.command == "context":
            params: dict[str, Any] = {}
            if args.file:
                params = _load_json_input(args.file)
            if not args.no_sync:
                engine.sync()
            res = engine.store.retrieve(
                str(params.get("query", args.query)),
                also_query=params.get("also", args.also),
                project=params.get("project", args.project or bridged_project),
                audience=str(params.get("audience", args.audience)),
                statuses=params.get("statuses", args.statuses),
                limit=int(params.get("limit", args.limit)),
                budget_chars=int(params.get("budget_chars", args.budget_chars)),
                strict=args.strict,
                near_name=args.near_name,
                use_glossary=not args.no_glossary,
                harness=args.harness,
            )
            if res["abstained"]:
                lines = [t("cli.context.empty", lang)]
            else:
                lines = [
                    t("cli.context.found", lang, count=len(res["records"]), used=res["used_chars"], budget=res["budget_chars"])
                ]
                for r in res["records"]:
                    lines.append(f"- [{r['score']}] {r['title']} ({r['source']})")
                    snippet = r["text"].strip().splitlines()[0][:140] if r.get("text") else ""
                    if snippet:
                        lines.append(f"  {snippet}")
            _emit(res, human=human, human_lines=lines)
            return 0

        if args.command == "snapshot":
            engine.sync()
            res = engine.store.snapshot_context(
                project=args.project or bridged_project, limit=args.limit, budget_chars=args.budget_chars
            )
            _emit(res, human=human, human_lines=[f"Snapshot: {len(res['records'])} records, {len(res['latest_receipts'])} recent receipts"])
            return 0

        if args.command == "note-read":
            res = note_read(engine, args.source)
            _emit(res, human=human, human_lines=[f"{res['source']} (sha256: {res['sha256']})\n\n{res['text']}"])
            return 0

        if args.command == "note-create":
            if args.file:
                data = _load_json_input(args.file)
                res = note_create(
                    engine,
                    str(data.get("source") or args.source),
                    str(data.get("text") or data.get("content") or ""),
                    metadata=data.get("metadata"),
                    idempotency_key=data.get("idempotency_key") or args.idempotency_key,
                    evidence_refs=data.get("evidence_refs") or args.evidence_refs,
                    session=args.session,
                )
            else:
                meta: dict[str, Any] = {"kind": args.kind, "visibility": args.visibility}
                if args.title:
                    meta["title"] = args.title
                if args.project or bridged_project:
                    meta["project"] = args.project or bridged_project
                if args.review_at:
                    meta["review_at"] = args.review_at
                res = note_create(
                    engine,
                    str(args.source),
                    args.text if args.text is not None else sys.stdin.read(),
                    metadata=meta,
                    idempotency_key=args.idempotency_key,
                    evidence_refs=args.evidence_refs,
                    session=args.session,
                )
            _emit(res, human=human, human_lines=[t("cli.note.created", lang, source=res["source"], sha=res["sha256"][:16])])
            return 0

        if args.command == "note-edit":
            if args.file:
                data = _load_json_input(args.file)
                res = note_edit(
                    engine,
                    str(data.get("source") or args.source),
                    expected_sha256=data.get("expected_sha256", data.get("expected_source_hash")),
                    content=data.get("content", data.get("text")),
                    edits=data.get("edits"),
                    idempotency_key=data.get("idempotency_key") or args.idempotency_key,
                    evidence_refs=data.get("evidence_refs") or args.evidence_refs,
                    session=args.session,
                )
            else:
                edits = [{"old": args.old, "new": args.new}] if args.old is not None and args.new is not None else None
                res = note_edit(
                    engine,
                    str(args.source),
                    expected_sha256=args.expected_sha256,
                    content=args.content,
                    edits=edits,
                    idempotency_key=args.idempotency_key,
                    evidence_refs=args.evidence_refs,
                    session=args.session,
                )
            _emit(res, human=human, human_lines=[t("cli.note.edited", lang, source=res["source"], sha=res["sha256"][:16])])
            return 0

        if args.command == "task-create":
            res = engine.create_task(
                task_id=args.id,
                title=args.title,
                body=args.body,
                source=args.source,
                project=args.project or bridged_project,
                status=args.status,
                priority=args.priority,
                due_at=args.due_at,
                completion_contract="strict" if args.strict else None,
                completion_criterion=args.criterion,
                evidence_refs=args.evidence_refs,
            )
            _emit(res, human=human, human_lines=[t("cli.task.created", lang, id=res["id"], source=res["source"])])
            return 0

        if args.command == "task-update":
            if args.file or (args.id is None):
                data = _load_json_input(args.file)
                res = engine.update_task(str(data["id"]), int(data["expected_revision"]), dict(data["changes"]))
            else:
                changes: dict[str, Any] = {}
                if args.status is not None:
                    changes["status"] = args.status
                if args.title is not None:
                    changes["title"] = args.title
                if args.project is not None:
                    changes["project"] = args.project
                if args.priority is not None:
                    changes["priority"] = args.priority
                if args.due_at is not None:
                    changes["due_at"] = args.due_at
                if args.strict:
                    changes["completion_contract"] = "strict"
                if args.criterion is not None:
                    changes["completion_criterion"] = args.criterion
                if args.evidence_refs is not None:
                    changes["evidence_refs"] = args.evidence_refs
                if args.expected_revision is None:
                    raise StoreError("task-update requires --expected-revision")
                res = engine.update_task(args.id, args.expected_revision, changes)
            _emit(
                res,
                human=human,
                human_lines=[t("cli.task.updated", lang, id=res["id"], revision=res["revision"], status=res["task_status"])],
            )
            return 0

        if args.command == "receipt":
            if args.file or (args.event_id is None):
                data = _load_json_input(args.file)
                res = engine.receipt(
                    event_id=str(data["event_id"]),
                    summary=str(data["summary"]),
                    refs=list(data["refs"]),
                    links=data.get("links"),
                    harness=args.harness or str(data.get("harness", "cli")),
                    session=args.session or data.get("session"),
                )
            else:
                summary = Path(args.summary_file).read_text(encoding="utf-8") if args.summary_file else (args.summary or "")
                res = engine.receipt(
                    event_id=args.event_id,
                    summary=summary,
                    refs=args.refs or [],
                    links=args.links,
                    harness=args.harness,
                    session=args.session,
                )
            key = "cli.receipt.replayed" if res["status"] == "replayed" else "cli.receipt.ok"
            _emit(res, human=human, human_lines=[t(key, lang, event_id=res["event_id"], source=res["source"], evidence="recorded")])
            return 0

        if args.command == "receipt-forget":
            res = engine.receipt_forget(event_id=args.event_id, receipt_hash=args.receipt_hash, apply=args.apply)
            _emit(res, human=human, human_lines=[json.dumps(res, ensure_ascii=False, indent=2)])
            return 0

        if args.command == "history":
            engine.sync()
            res = engine.store.history(args.record_id, audience=args.audience)
            _emit(res, human=human, human_lines=[f"#{e['sequence']} {e['event_type']} @ {e['created_at']}" for e in res])
            return 0

        if args.command == "session-writes":
            rows = WriteLog(engine.state_dir, engine.vault_root).query(session_key=args.session, source=args.source)
            _emit({"writes": rows}, human=human, human_lines=[f"{r['at']} [{r['session_key']}] {r['rel_path']}" for r in rows])
            return 0

        if args.command == "session-undo":
            res = session_undo(engine, args.session, apply=args.apply)
            _emit(res, human=human, human_lines=[json.dumps(res, ensure_ascii=False, indent=2)])
            return 0

        if args.command == "checkpoint":
            res = checkpoint(
                engine,
                summary=args.summary,
                next_steps=args.next_steps,
                refs=args.refs,
                session=args.session,
                harness=args.harness,
                dry_run=args.dry_run,
            )
            _emit(res, human=human, human_lines=[f"Checkpoint updated {res['last_session']} (touched: {len(res['touched'])})"])
            return 0

        if args.command == "goal":
            val = "" if args.clear else args.set_goal
            res = set_session_goal(engine.state_dir, args.session, val)
            _emit(res, human=human, human_lines=[f"Goal ({res['session']}): {res.get('goal') or '(none)'}"])
            return 0

        if args.command == "companion-compact":
            res = compact_companion(engine, keep_sections=args.keep, dry_run=args.dry_run)
            _emit(res, human=human, human_lines=[f"Companion compact: {len(res['moved'])} file(s)"])
            return 0

        if args.command == "state-compact":
            res = engine.store.compact_state(dry_run=args.dry_run)
            _emit(res, human=human, human_lines=[f"State compact ({res['status']}): pruned {res['pruned_events']} / prunable {res['prunable_events']}"])
            return 0

        if args.command == "observation":
            ledger = ObservationLedger(engine.state_dir)
            if args.obs_cmd == "add":
                res = ledger.add(obs_type=args.type, text=args.text, quote=args.quote, session=args.session)
            elif args.obs_cmd == "list":
                res = {"observations": ledger.list_items(include_all=args.include_all)}
            elif args.obs_cmd == "approve":
                res = ledger.approve(engine, args.id, args.confirm)
            else:
                res = ledger.reject(args.id, args.reason)
            _emit(res, human=human, human_lines=[json.dumps(res, ensure_ascii=False, indent=2)])
            return 0

        if args.command == "learn":
            lq = LearningQueue(engine.state_dir)
            if args.learn_cmd == "stage":
                res = lq.stage(title=args.title, summary=args.summary, project=args.project or bridged_project)
            elif args.learn_cmd == "list":
                res = {"candidates": lq.list_items()}
            else:
                res = lq.clear(args.id)
            _emit(res, human=human, human_lines=[json.dumps(res, ensure_ascii=False, indent=2)])
            return 0

        if args.command == "feedback":
            usage = NoteUsageStore(engine.state_dir)
            if args.list_flagged:
                res = {"flagged": usage.flagged_notes(engine)}
            else:
                if not args.target or not args.verdict:
                    raise StoreError("Provide `<note-id-or-path> <ok|wrong|stale>` or `--list`")
                res = usage.record_feedback(engine, args.target, args.verdict)
            _emit(res, human=human, human_lines=[json.dumps(res, ensure_ascii=False, indent=2)])
            return 0

        if args.command == "doctor":
            res = doctor(engine)
            status_lbl = t(f"cli.doctor.{res['status']}", lang)
            lines = [
                f"=== {t('cli.doctor.title', lang)} (v{res['version']}) ===",
                t("cli.doctor.status", lang, status=status_lbl, score=res["score"]),
                t("cli.doctor.vault", lang, vault=res["vault"]),
                t("cli.doctor.state", lang, state=res["state"]),
                t(
                    "cli.doctor.records",
                    lang,
                    records=res["counts"]["records"],
                    receipts=res["counts"]["receipts"],
                    tasks=res["counts"]["tasks"],
                ),
            ]
            for it in res["issues"]:
                lines.append(f"  [ERROR] {it['code']}: {it['message']}")
            for w in res["warnings"]:
                lines.append(f"  [WARN]  {w['code']}: {w['message']}")
            _emit(res, human=human, human_lines=lines)
            return 0

        if args.command == "lint":
            res = lint_vault(engine)
            lines = [
                f"=== {t('cli.lint.title', lang)} ===",
                f"Notes: {res['total_notes']} | Links: {res['total_edges']} | Broken: {res['broken_link_count']} | Orphans: {res['orphan_count']}",
            ]
            for b in res["broken_links"][:15]:
                lines.append(f"  - Broken link in {b['source']}: [[{b['link']}]]")
            _emit(res, human=human, human_lines=lines)
            return 0

        if args.command == "moc":
            engine.sync()
            res = generate_moc(engine, output_rel=args.output, project=args.project or bridged_project)
            _emit(res, human=human, human_lines=[f"MOC generated at {res['source']} ({res['notes']} notes in {res['groups']} groups)"])
            return 0

        if args.command == "audit":
            engine.sync()
            res = audit_memory(engine, target_source=args.source)
            lines = [
                f"=== {t('cli.audit.title', lang)} ===",
                f"Scanned: {res['scanned_notes']} | Overlaps: {len(res['overlaps'])} | Contradictions: {len(res['status_contradictions'])}",
            ]
            _emit(res, human=human, human_lines=lines)
            return 0

        if args.command == "triage":
            res = triage_vault(engine, digest_days=args.digest_days)
            lines = [
                f"=== {t('cli.triage.title', lang)} ===",
                f"Recent knowledge ({args.digest_days}d): {len(res['recent_knowledge'])} | Due reviews: {res['review']['due_total']}",
            ]
            _emit(res, human=human, human_lines=lines)
            return 0

        if args.command == "recap":
            res = recap(engine, days=args.days, limit=args.limit, since=args.since, until=args.until)
            lines = [f"=== {t('cli.recap.title', lang, days=args.days)} ==="]
            if not res["entries"]:
                lines.append(t("cli.recap.empty", lang))
            else:
                for e in res["entries"]:
                    lines.append(f"- {e['date']} [{e['harness']}] {e['event_id']}: {e['summary']}")
            _emit(res, human=human, human_lines=lines)
            return 0

        if args.command == "selftest":
            qfile = Path(args.questions) if args.questions else None
            res = selftest(engine, questions_file=qfile, limit=args.limit, budget_chars=args.budget_chars)
            _emit(res, human=human, human_lines=[f"Selftest: {res['passed']}/{res['total']} passed ({res['pass_rate']*100:.1f}%)"])
            return 0

        if args.command == "capture":
            fpath = Path(args.file_path) if args.file_path else None
            res = capture_item(
                engine,
                text=args.text,
                url=args.url,
                title=args.title,
                file_path=fpath,
                tags=args.tags,
                project=args.project or bridged_project,
            )
            _emit(res, human=human, human_lines=[t("cli.capture.ok", lang, source=res["source"])])
            return 0

        if args.command == "ingest-server":
            run_ingest_server(engine, host=args.host, port=args.port, token=args.token)
            return 0

        if args.command == "hook":
            raw_in = sys.stdin.read().strip()
            payload = json.loads(raw_in) if raw_in else {}
            res = handle_hook(engine, harness=args.harness, event=args.event, payload=payload, project=args.project or bridged_project)
            print(json.dumps(res, ensure_ascii=False))
            return 0

        if args.command == "mcp":
            MyBrainMCPServer(engine).serve_stdio()
            return 0

        if args.command == "web":
            server = build_web_server(
                engine,
                host=args.host,
                port=args.port,
                lang=lang,
                read_only=args.read_only,
                idle_minutes=args.idle_minutes,
            )
            url = f"http://{args.host}:{args.port}"
            print(t("cli.web.starting", lang, url=url, idle=args.idle_minutes), flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return 0

        if args.command == "preferences":
            pref_path = ensure_private_dir(engine.state_dir) / "preferences.json"
            prefs = json.loads(pref_path.read_text(encoding="utf-8")) if pref_path.is_file() else {"language": lang, "mode": "normal"}
            if args.set_lang:
                prefs["language"] = normalize_lang(args.set_lang)
            if args.mode:
                prefs["mode"] = args.mode
            if args.set_lang or args.mode:
                atomic_write_text(pref_path, json.dumps(prefs, ensure_ascii=False, indent=2) + "\n", private=True)
            if args.exclude_dir:
                idx_path = engine.state_dir / "index.json"
                idx_cfg = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.is_file() else {"excluded_dirs": []}
                dirs = list(idx_cfg.get("excluded_dirs") or [])
                if args.exclude_dir not in dirs:
                    dirs.append(args.exclude_dir)
                idx_cfg["excluded_dirs"] = dirs
                atomic_write_text(idx_path, json.dumps(idx_cfg, ensure_ascii=False, indent=2) + "\n", private=True)
                prefs["excluded_dirs"] = dirs
            _emit(prefs, human=human, human_lines=[f"Language: {prefs.get('language')} | Mode: {prefs.get('mode')}"])
            return 0

        parser.print_help()
        return 1

    except Exception as exc:
        err = {"error": str(exc), "type": type(exc).__name__}
        if human:
            print(f"Error: {exc}", file=sys.stderr)
        else:
            print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1
