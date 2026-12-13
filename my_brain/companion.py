"""Companion memory bootstrap, lossless monthly compaction, goals, and checkpoints.

Manages the 5 canonical companion files under `850-Companion/` (also detects
decorated folders like `🔮 850-Companion/` for full compatibility):
- Core.md          (user identity, background, projects, preferences)
- Soul.md          (agent persona, tone, collaboration style)
- Rules.md         (standing rules & constraints; also reads Kurallar.md)
- Threads.md       (active open threads and ongoing questions)
- Last-Session.md  (handoff summary from the latest session)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_brain.i18n import t
from my_brain.locking import (
    atomic_write_text,
    ensure_private_dir,
    save_preimage_backup,
    vault_writer_lock,
)
from my_brain.markdown import decode_strict_utf8, render_markdown
from my_brain.notes import WriteLog
from my_brain.secrets import has_secret
from my_brain.store import StoreError
from my_brain.sync import SyncEngine

COMPANION_CANDIDATE_DIRS = ("850-Companion", "🔮 850-Companion", "companion")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def companion_dir(vault_root: Path) -> Path:
    """Locate existing companion directory or return canonical `850-Companion`."""
    for name in COMPANION_CANDIDATE_DIRS:
        cand = vault_root / name
        if cand.is_dir() and not cand.is_symlink():
            return cand
    return vault_root / "850-Companion"


def bootstrap_companion(vault_root: Path, *, lang: str = "en") -> dict[str, Any]:
    """Create missing companion Markdown files without overwriting existing ones."""
    cdir = companion_dir(vault_root)
    created: list[str] = []
    skipped: list[str] = []

    templates = {
        "Core.md": (
            {"id": "companion-core", "kind": "profile", "visibility": "internal", "updated_at": _now_iso()},
            f"# {t('companion.core.title', lang)}\n\n- Name:\n- Primary Languages: {lang}\n- Role & Focus:\n- Key Projects:\n",
        ),
        "Soul.md": (
            {"id": "companion-soul", "kind": "preference", "visibility": "internal", "updated_at": _now_iso()},
            f"# {t('companion.soul.title', lang)}\n\n- Be direct, concise, and source-grounded.\n- Always cite vault file paths when recalling past decisions.\n- Never fabricate memory or mark tasks done without evidence.\n",
        ),
        "Rules.md": (
            {"id": "companion-rules", "kind": "preference", "visibility": "internal", "updated_at": _now_iso()},
            f"# {t('companion.rules.title', lang)}\n\n- Never store API keys, passwords, or seed phrases in vault notes.\n- Ask before overwriting manually edited files.\n- Record a source-linked receipt after meaningful work.\n",
        ),
        "Threads.md": (
            {"id": "companion-threads", "kind": "note", "visibility": "internal", "updated_at": _now_iso()},
            f"# {t('companion.threads.title', lang)}\n\n<!-- Track open topics and ongoing questions here. -->\n",
        ),
        "Last-Session.md": (
            {"id": "companion-last-session", "kind": "note", "visibility": "internal", "updated_at": _now_iso()},
            f"# {t('companion.last_session.title', lang)}\n\n<!-- Updated via `my-brain checkpoint` at the end of meaningful sessions. -->\n",
        ),
    }

    with vault_writer_lock(vault_root):
        cdir.mkdir(parents=True, exist_ok=True)
        for fname, (meta, body) in templates.items():
            target = cdir / fname
            if target.exists():
                skipped.append(target.relative_to(vault_root).as_posix())
            else:
                atomic_write_text(target, render_markdown(meta, body))
                created.append(target.relative_to(vault_root).as_posix())

    return {"companion_dir": cdir.relative_to(vault_root).as_posix(), "created": created, "skipped": skipped}


def read_companion_summary(vault_root: Path, *, max_chars_per_file: int = 1600) -> dict[str, Any]:
    """Read opening companion context safely (skipping private or unreadable files)."""
    cdir = companion_dir(vault_root)
    files: dict[str, str] = {}
    unreadable: list[str] = []
    names = ("Core.md", "Soul.md", "Rules.md", "Kurallar.md", "Threads.md", "Last-Session.md")

    for name in names:
        p = cdir / name
        if not p.is_file() or p.is_symlink():
            continue
        try:
            text = decode_strict_utf8(p.read_bytes())
        except Exception:
            unreadable.append(p.relative_to(vault_root).as_posix())
            continue
        if len(text) > max_chars_per_file:
            text = text[:max_chars_per_file].rstrip() + "\n...[clipped]"
        files[name] = text

    return {
        "status": "partial" if unreadable else "ok",
        "dir": cdir.relative_to(vault_root).as_posix() if cdir.exists() else None,
        "files": files,
        "unreadable_sources": unreadable,
    }


def compact_companion(
    engine: SyncEngine,
    *,
    keep_sections: int = 5,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Move older `## ` entries from Last-Session.md / Threads.md verbatim into monthly private archive.

    Deletes nothing: every moved entry is appended verbatim to
    `<companion>/Archive/YYYY-MM.md` before trimming the live note.
    """
    cdir = companion_dir(engine.vault_root)
    archive_dir = cdir / "Archive"
    month_tag = datetime.now(timezone.utc).strftime("%Y-%m")
    moved: list[dict[str, Any]] = []

    for fname in ("Last-Session.md", "Threads.md"):
        target = cdir / fname
        if not target.is_file() or target.is_symlink():
            continue
        raw_bytes = target.read_bytes()
        text = decode_strict_utf8(raw_bytes)
        parts = text.split("\n## ")
        if len(parts) <= keep_sections + 1:
            continue

        header = parts[0]
        sections = ["## " + p for p in parts[1:]]
        to_archive = sections[:-keep_sections]
        to_keep = sections[-keep_sections:]
        archive_file = archive_dir / f"{fname[:-3]}-{month_tag}.md"

        moved.append(
            {
                "source": target.relative_to(engine.vault_root).as_posix(),
                "archive": archive_file.relative_to(engine.vault_root).as_posix(),
                "archived_sections": len(to_archive),
                "kept_sections": len(to_keep),
            }
        )
        if dry_run:
            continue

        with vault_writer_lock(engine.vault_root):
            save_preimage_backup(engine.vault_root, target.relative_to(engine.vault_root).as_posix(), raw_bytes)
            archive_dir.mkdir(parents=True, exist_ok=True)
            existing_archive = decode_strict_utf8(archive_file.read_bytes()) if archive_file.is_file() else (
                render_markdown(
                    {"kind": "archive", "visibility": "private", "status": "archived", "updated_at": _now_iso()},
                    f"# Archived {fname[:-3]} ({month_tag})\n",
                )
            )
            archive_addition = "\n\n" + "\n\n".join(s.strip() for s in to_archive) + "\n"
            atomic_write_text(archive_file, existing_archive.rstrip() + archive_addition)

            new_live = header.rstrip() + "\n\n" + "\n\n".join(s.strip() for s in to_keep) + "\n"
            atomic_write_text(target, new_live)

    if moved and not dry_run:
        engine.sync()
    return {"dry_run": dry_run, "moved": moved}


def set_session_goal(state_dir: Path, session: str, goal: str | None) -> dict[str, Any]:
    """Store, read, or clear an opt-in machine-local goal for a session."""
    ensure_private_dir(state_dir)
    db_path = state_dir / "goals.sqlite3"
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS session_goals (session TEXT PRIMARY KEY, goal TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        if goal is None:
            row = conn.execute("SELECT goal, updated_at FROM session_goals WHERE session = ?", (session,)).fetchone()
            return {"session": session, "goal": row["goal"] if row else None, "updated_at": row["updated_at"] if row else None}
        if goal == "":
            conn.execute("DELETE FROM session_goals WHERE session = ?", (session,))
            conn.commit()
            return {"session": session, "goal": None, "cleared": True}
        finding = has_secret(goal)
        if finding:
            raise StoreError(f"Secret blocked in session goal: {finding.kind}")
        now = _now_iso()
        conn.execute(
            "INSERT INTO session_goals(session, goal, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(session) DO UPDATE SET goal = excluded.goal, updated_at = excluded.updated_at",
            (session, goal.strip(), now),
        )
        conn.commit()
        return {"session": session, "goal": goal.strip(), "updated_at": now}
    finally:
        conn.close()


def checkpoint(
    engine: SyncEngine,
    *,
    summary: str,
    next_steps: list[str] | None = None,
    refs: list[str] | None = None,
    session: str | None = None,
    harness: str = "cli",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Unified session checkpoint handoff: updates Last-Session.md, lists touched notes, and records receipt."""
    if not summary or not summary.strip():
        raise StoreError("Checkpoint requires a non-empty summary")
    finding = has_secret(summary)
    if finding:
        raise StoreError(f"Secret blocked in checkpoint summary: {finding.kind}")

    touched: list[str] = []
    if session:
        rows = WriteLog(engine.state_dir, engine.vault_root).query(session_key=session)
        for r in rows:
            if r["rel_path"] not in touched:
                touched.append(r["rel_path"])

    cdir = companion_dir(engine.vault_root)
    last_session = cdir / "Last-Session.md"
    now = _now_iso()
    card_lines = [f"## {now} ({harness})", "", summary.strip()]
    if next_steps:
        card_lines.append("")
        card_lines.append("### Next Steps")
        for step in next_steps:
            card_lines.append(f"- {step.strip()}")
    if refs:
        card_lines.append("")
        card_lines.append("Refs: " + ", ".join(f"`{r}`" for r in refs))
    card = "\n".join(card_lines) + "\n"

    result: dict[str, Any] = {
        "dry_run": dry_run,
        "last_session": last_session.relative_to(engine.vault_root).as_posix(),
        "touched": touched[:20],
        "touched_more": max(0, len(touched) - 20),
        "receipt": None,
    }
    if dry_run:
        return result

    with vault_writer_lock(engine.vault_root):
        cdir.mkdir(parents=True, exist_ok=True)
        if last_session.is_file():
            old_bytes = last_session.read_bytes()
            save_preimage_backup(engine.vault_root, last_session.relative_to(engine.vault_root).as_posix(), old_bytes)
            existing = decode_strict_utf8(old_bytes).rstrip()
            atomic_write_text(last_session, existing + "\n\n" + card)
        else:
            meta = {"id": "companion-last-session", "kind": "note", "visibility": "internal", "updated_at": now}
            atomic_write_text(last_session, render_markdown(meta, f"# Last Session Handoff\n\n{card}"))

    engine.sync()

    receipt_refs = list(refs or [])
    ls_rel = last_session.relative_to(engine.vault_root).as_posix()
    if ls_rel not in receipt_refs:
        receipt_refs.append(ls_rel)
    import hashlib as _hashlib

    digest = _hashlib.sha256(summary.strip().encode("utf-8")).hexdigest()[:8]
    event_id = f"checkpoint-{now.replace(':', '').replace('-', '')}-{digest}"
    result["receipt"] = engine.receipt(
        event_id=event_id,
        summary=summary.strip(),
        refs=receipt_refs,
        harness=harness,
        session=session,
    )
    return result
