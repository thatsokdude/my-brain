"""Universal AI Agent lifecycle hook runner (SessionStart, UserPromptSubmit, PostToolUse, Stop).

Supports Claude Code, Codex CLI, Google Antigravity, Kiro, OpenCode, and Pi/OMP
with a unified fail-open protocol:
- SessionStart: delivers companion summary, active snapshot, pending unsaved
  correction cues, and flagged feedback counts.
- UserPromptSubmit: runs strict heading-aware passage retrieval with session
  context deduplication, records deliveries, and detects multilingual user
  correction/preference cues without storing raw prompts.
- PostToolUse: tracks editor writes (`Edit`/`Write`/`apply_patch`) in the edit
  window so Stop knows whether a receipt should be reminded.
- Stop: emits a one-shot non-blocking reminder if notes were modified during the
  session without recording a source-linked receipt.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_brain.companion import companion_dir, read_companion_summary
from my_brain.i18n.nlp import detect_correction_cue, has_opt_out_marker
from my_brain.locking import atomic_write_text, ensure_private_dir
from my_brain.observations import NoteUsageStore
from my_brain.sync import SyncEngine

_EDITOR_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch", "replace_file_content", "write_to_file"})


def _rules_signature(vault_root: Path) -> str:
    """Hash mtime+size of standing rule files to detect if corrections were saved."""
    cdir = companion_dir(vault_root)
    parts: list[str] = []
    for name in ("Rules.md", "Kurallar.md", "Core.md", "Soul.md"):
        p = cdir / name
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            parts.append(f"{name}:{st.st_size}:{st.st_mtime_ns}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _session_id(payload: dict[str, Any]) -> str:
    raw = str(payload.get("session_id") or payload.get("conversation_id") or os.environ.get("MY_BRAIN_SESSION") or "default")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _load_session_state(state_dir: Path, sid: str) -> dict[str, Any]:
    path = ensure_private_dir(state_dir / "sessions") / f"{sid}.json"
    if not path.is_file():
        return {"delivered_ids": [], "edited": False, "reminded": False, "optout": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"delivered_ids": [], "edited": False, "reminded": False, "optout": False}
    except (OSError, ValueError):
        return {"delivered_ids": [], "edited": False, "reminded": False, "optout": False}


def _save_session_state(state_dir: Path, sid: str, data: dict[str, Any]) -> None:
    path = ensure_private_dir(state_dir / "sessions") / f"{sid}.json"
    data["updated_at"] = time.time()
    atomic_write_text(path, json.dumps(data, ensure_ascii=False), private=True)


def _format_hook_output(harness: str, event: str, message: str | None) -> dict[str, Any]:
    if not message:
        return {"decision": "stop"} if (harness == "antigravity" and event == "Stop") else {}
    if harness in ("claude", "codex", "kiro"):
        return {
            "hookSpecificOutput": {
                "hookEventName": event,
                "additionalContext": message,
            }
        }
    if harness == "antigravity":
        if event == "Stop":
            return {"decision": "stop", "message": message}
        return {"additionalContext": message}
    return {"additionalContext": message}


def handle_hook(
    engine: SyncEngine,
    *,
    harness: str,
    event: str,
    payload: dict[str, Any],
    project: str | None = None,
) -> dict[str, Any]:
    """Handle one lifecycle hook event safely (fail-open, bounded latency)."""
    try:
        return _handle_hook_inner(engine, harness=harness, event=event, payload=payload, project=project)
    except Exception:
        return _format_hook_output(harness, event, None)


def _handle_hook_inner(
    engine: SyncEngine,
    *,
    harness: str,
    event: str,
    payload: dict[str, Any],
    project: str | None,
) -> dict[str, Any]:
    sid = _session_id(payload)
    sess = _load_session_state(engine.state_dir, sid)

    # Check mode preference (normal / economic / manual)
    pref_path = engine.state_dir / "preferences.json"
    mode = "normal"
    if pref_path.is_file():
        try:
            mode = str(json.loads(pref_path.read_text(encoding="utf-8")).get("mode", "normal")).lower()
        except (OSError, ValueError):
            pass
    if mode == "manual":
        return _format_hook_output(harness, event, None)

    if event == "SessionStart":
        lines: list[str] = [f"[My Brain] Vault connected: {engine.vault_root.name} (session: {sid})"]
        comp = read_companion_summary(engine.vault_root, max_chars_per_file=900)
        for fname in ("Core.md", "Rules.md", "Kurallar.md", "Threads.md", "Last-Session.md"):
            if fname in comp["files"]:
                lines.append(f"--- {fname} ---\n{comp['files'][fname]}")

        snap = engine.store.snapshot_context(audience="internal", budget_chars=2500, limit=5, project=project)
        if snap["records"]:
            lines.append("--- Active Context Snapshot ---")
            for r in snap["records"]:
                lines.append(f"- [{r['kind']}] {r['title']} ({r['source']}){' [' + str(r['status']) + ']' if r.get('status') else ''}")

        # Report unsaved multilingual correction cues from prior sessions
        cues_dir = engine.state_dir / "correction-cues"
        if cues_dir.is_dir():
            cur_sig = _rules_signature(engine.vault_root)
            unsaved = 0
            latest_day = ""
            for p in cues_dir.glob("*.json"):
                if p.stem == f"{harness}-{sid}":
                    continue
                try:
                    c = json.loads(p.read_text(encoding="utf-8"))
                    if c.get("rules") == cur_sig and (time.time() - float(c.get("last", 0))) <= 7 * 86400:
                        unsaved += 1
                        day = datetime.fromtimestamp(float(c["last"]), timezone.utc).strftime("%Y-%m-%d")
                        latest_day = max(latest_day, day)
                except (OSError, ValueError):
                    continue
            if unsaved:
                lines.append(
                    f"Earlier sessions with a possible user correction/preference and no change to Rules.md/Core.md/Soul.md since: {unsaved} (latest {latest_day}). Review and save what still holds."
                )

        flagged = NoteUsageStore(engine.state_dir).flagged_notes(engine)
        if flagged:
            lines.append(f"Notes marked wrong or stale more often than ok: {len(flagged)}. Run `my-brain feedback --list`.")

        return _format_hook_output(harness, event, "\n\n".join(lines))

    if event == "UserPromptSubmit":
        prompt = str(payload.get("prompt") or payload.get("user_prompt") or "")
        if not prompt.strip():
            return _format_hook_output(harness, event, None)
        if has_opt_out_marker(prompt):
            sess["optout"] = True
            _save_session_state(engine.state_dir, sid, sess)
            return _format_hook_output(harness, event, None)

        # Track unsaved correction cues (never stores prompt text!)
        if not sess.get("optout") and detect_correction_cue(prompt):
            cues_dir = ensure_private_dir(engine.state_dir / "correction-cues")
            atomic_write_text(
                cues_dir / f"{harness}-{sid}.json",
                json.dumps({"last": time.time(), "rules": _rules_signature(engine.vault_root)}),
                private=True,
            )

        if mode == "economic":
            return _format_hook_output(harness, event, None)

        already_delivered = set(sess.get("delivered_ids") or [])
        res = engine.store.retrieve(
            prompt,
            project=project,
            audience="internal",
            limit=4,
            budget_chars=5000,
            strict=True,
            exclude_ids=already_delivered,
            harness=harness,
        )
        if res["abstained"] or not res["records"]:
            return _format_hook_output(harness, event, None)

        usage = NoteUsageStore(engine.state_dir)
        for rec in res["records"]:
            usage.record_delivery(rec)
            warn = usage.version_warning(rec)
            if warn:
                rec["local_feedback"] = warn
            already_delivered.add(rec["id"])

        sess["delivered_ids"] = list(already_delivered)[-100:]
        _save_session_state(engine.state_dir, sid, sess)

        envelope = {
            "source": "my-brain",
            "session": sid,
            "records": res["records"],
            "citations": res["citations"],
            "unmatched_terms": res.get("unmatched_terms", [])[:8],
        }
        return _format_hook_output(harness, event, json.dumps(envelope, ensure_ascii=False))

    if event == "PostToolUse":
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        if tool_name in _EDITOR_TOOLS:
            sess["edited"] = True
            _save_session_state(engine.state_dir, sid, sess)
        return _format_hook_output(harness, event, None)

    if event == "Stop":
        if sess.get("edited") and not sess.get("reminded") and not sess.get("optout"):
            # Check if a receipt was recorded for this session
            has_rcpt = any(r.get("session") == sid for r in engine.store.list_receipts())
            if not has_rcpt:
                sess["reminded"] = True
                _save_session_state(engine.state_dir, sid, sess)
                return _format_hook_output(
                    harness,
                    event,
                    f"[My Brain] Files were modified in session {sid} without a work receipt. "
                    f"Consider recording a receipt with `my-brain receipt --event-id ... --summary ... --ref ... --session {sid}`.",
                )
        return _format_hook_output(harness, event, None)

    return _format_hook_output(harness, event, None)
