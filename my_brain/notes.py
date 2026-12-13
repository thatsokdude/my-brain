"""Cooperative human note I/O, idempotency journal, write log, and session undo.

Matches avenoxbeyin's human-note write safety contract:
- Exact-byte SHA-256 preconditions (`note-read` -> `note-edit`)
- Cooperative vault writer lock (`vault_writer_lock`)
- Preimage byte backups before every replacement
- Secret scanning & strict UTF-8/NUL checks before acquiring locks
- Local idempotency key journal (`.my-brain-write/idempotency/`)
- Session write audit log (`state/writes.sqlite3`) and `session-undo`
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_brain.locking import (
    atomic_write_bytes,
    atomic_write_text,
    ensure_private_dir,
    save_preimage_backup,
    sha256_bytes,
    vault_writer_lock,
)
from my_brain.markdown import (
    decode_strict_utf8,
    parse_markdown,
    render_markdown,
    resolve_vault_path,
    validate_utf8_text,
)
from my_brain.secrets import has_secret, is_sensitive_path
from my_brain.store import RecordConflictError, StoreError
from my_brain.sync import SyncEngine

_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class WriteLog:
    """Machine-local `state/writes.sqlite3` recording which session wrote which note."""

    def __init__(self, state_dir: Path, vault_root: Path) -> None:
        self.state_dir = state_dir
        self.vault_root = vault_root.resolve()
        self.db_path = state_dir / "writes.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        ensure_private_dir(self.state_dir)
        conn = sqlite3.connect(str(self.db_path), timeout=2.0)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS write_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                harness TEXT NOT NULL,
                kind TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                before_sha256 TEXT,
                after_sha256 TEXT NOT NULL,
                backup_path TEXT,
                at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_wl_session ON write_log(session_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_wl_path ON write_log(rel_path)")
        return conn

    def record(
        self,
        *,
        session_key: str,
        harness: str,
        kind: str,
        rel_path: str,
        before_sha256: str | None,
        after_sha256: str,
        backup_path: str | None = None,
    ) -> None:
        try:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO write_log(session_key, harness, kind, rel_path, before_sha256, after_sha256, backup_path, at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (session_key, harness, kind, rel_path, before_sha256, after_sha256, backup_path, _now_iso()),
                )
                conn.commit()
                if os.name != "nt":
                    try:
                        os.chmod(self.db_path, 0o600)
                    except OSError:
                        pass
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    def query(self, *, session_key: str | None = None, source: str | None = None) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        conn = self._connect()
        try:
            if session_key and source:
                rows = conn.execute(
                    "SELECT * FROM write_log WHERE session_key = ? AND rel_path = ? ORDER BY id ASC",
                    (session_key, source),
                ).fetchall()
            elif session_key:
                rows = conn.execute(
                    "SELECT * FROM write_log WHERE session_key = ? ORDER BY id ASC",
                    (session_key,),
                ).fetchall()
            elif source:
                rows = conn.execute(
                    "SELECT * FROM write_log WHERE rel_path = ? ORDER BY id ASC",
                    (source,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM write_log ORDER BY id DESC LIMIT 100").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def _idempotency_path(vault_root: Path, key: str) -> Path:
    d = ensure_private_dir(vault_root / ".my-brain-write" / "idempotency")
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return d / f"{h}.json"


def _check_idempotency_key(key: str | None) -> str | None:
    if key is None:
        return None
    if not isinstance(key, str) or not _IDEMPOTENCY_KEY_RE.match(key):
        raise StoreError("idempotency_key must match ^[A-Za-z0-9_-]{1,128}$")
    return key


def _validate_note_evidence_refs(vault_root: Path, note_rel: str, refs: list[str] | None) -> list[str]:
    if not refs:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in refs:
        norm, _ = resolve_vault_path(vault_root, raw, must_exist=True)
        if norm == note_rel:
            raise StoreError("Note cannot cite itself in evidence_refs")
        if is_sensitive_path(norm):
            raise StoreError(f"Sensitive path rejected in evidence_refs: {norm}")
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def note_read(engine: SyncEngine, rel_path: str) -> dict[str, Any]:
    """Read a Markdown note with its exact byte SHA-256 and parsed frontmatter."""
    norm, abs_path = resolve_vault_path(engine.vault_root, rel_path, must_exist=True)
    with vault_writer_lock(engine.vault_root):
        raw = abs_path.read_bytes()
    text = decode_strict_utf8(raw)
    parsed = parse_markdown(text, fallback_title=abs_path.stem)
    return {
        "source": norm,
        "sha256": sha256_bytes(raw),
        "bytes": len(raw),
        "title": parsed.title,
        "metadata": parsed.metadata,
        "text": text,
    }


def note_create(
    engine: SyncEngine,
    rel_path: str,
    text: str,
    *,
    metadata: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    evidence_refs: list[str] | None = None,
    session: str | None = None,
    harness: str = "cli",
    allow_secrets: bool = False,
) -> dict[str, Any]:
    """Create a new Markdown note without overwriting existing files."""
    validate_utf8_text(text)
    key = _check_idempotency_key(idempotency_key)
    norm, abs_path = resolve_vault_path(engine.vault_root, rel_path, must_exist=False)
    if not norm.lower().endswith(".md"):
        raise StoreError("Note path must end with .md")

    if not allow_secrets:
        finding = has_secret(text)
        if finding:
            raise StoreError(f"Secret blocked in note content: {finding.kind}")

    caller_meta = dict(metadata or {})
    caller_meta.pop("idempotency_key", None)

    req_fingerprint = sha256_bytes(
        json.dumps(
            {"op": "note-create", "source": norm, "text": text, "metadata": caller_meta, "evidence_refs": evidence_refs or []},
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    )

    meta = dict(caller_meta)
    if "updated_at" not in meta:
        meta["updated_at"] = _now_iso()

    with vault_writer_lock(engine.vault_root):
        if key:
            jpath = _idempotency_path(engine.vault_root, key)
            if jpath.is_file():
                rec = json.loads(jpath.read_text(encoding="utf-8"))
                if rec.get("fingerprint") != req_fingerprint:
                    raise RecordConflictError(f"idempotency_key '{key}' reused for a different request")
                if rec.get("status") == "committed":
                    if not abs_path.is_file() or sha256_bytes(abs_path.read_bytes()) != rec.get("after_sha256"):
                        raise RecordConflictError("Committed idempotent note was later modified or deleted")
                    return {**rec["result"], "idempotent": True}

        norm_ev = _validate_note_evidence_refs(engine.vault_root, norm, evidence_refs)
        if norm_ev:
            meta["evidence_refs"] = norm_ev

        if abs_path.exists():
            raise RecordConflictError(f"Note already exists: {norm}")

        rendered = render_markdown(meta, text) if metadata is not None or norm_ev else (text if text.endswith("\n") else text + "\n")
        raw_out = rendered.encode("utf-8")
        after_sha = sha256_bytes(raw_out)

        atomic_write_bytes(abs_path, raw_out)
        engine.sync()

        if session:
            WriteLog(engine.state_dir, engine.vault_root).record(
                session_key=session,
                harness=harness,
                kind="cli",
                rel_path=norm,
                before_sha256=None,
                after_sha256=after_sha,
            )

        res = {"status": "created", "source": norm, "sha256": after_sha, "evidence_refs": norm_ev}
        if key:
            atomic_write_text(
                _idempotency_path(engine.vault_root, key),
                json.dumps(
                    {
                        "status": "committed",
                        "fingerprint": req_fingerprint,
                        "after_sha256": after_sha,
                        "created_at": time.time(),
                        "result": res,
                    },
                    ensure_ascii=False,
                ),
                private=True,
            )
        return res


def note_edit(
    engine: SyncEngine,
    rel_path: str,
    *,
    expected_sha256: str | None,
    content: str | None = None,
    edits: list[dict[str, str]] | None = None,
    idempotency_key: str | None = None,
    evidence_refs: list[str] | None = None,
    session: str | None = None,
    harness: str = "cli",
    allow_secrets: bool = False,
) -> dict[str, Any]:
    """Safely edit a human Markdown note with exact-byte SHA-256 precondition & preimage backup."""
    if content is None and not edits:
        raise StoreError("Supply either 'content' or non-empty 'edits'")
    if content is not None and edits:
        raise StoreError("Supply either 'content' or 'edits', not both")
    if content is not None:
        validate_utf8_text(content)
    if edits:
        for e in edits:
            validate_utf8_text(str(e.get("new", "")))

    key = _check_idempotency_key(idempotency_key)
    norm, abs_path = resolve_vault_path(engine.vault_root, rel_path, must_exist=False)

    req_fingerprint = sha256_bytes(
        json.dumps(
            {
                "op": "note-edit",
                "source": norm,
                "expected_sha256": expected_sha256,
                "content": content,
                "edits": edits,
                "evidence_refs": evidence_refs or [],
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    )

    with vault_writer_lock(engine.vault_root):
        if key:
            jpath = _idempotency_path(engine.vault_root, key)
            if jpath.is_file():
                rec = json.loads(jpath.read_text(encoding="utf-8"))
                if rec.get("fingerprint") != req_fingerprint:
                    raise RecordConflictError(f"idempotency_key '{key}' reused for a different request")
                if rec.get("status") == "committed":
                    if not abs_path.is_file() or sha256_bytes(abs_path.read_bytes()) != rec.get("after_sha256"):
                        raise RecordConflictError("Committed idempotent edit was later changed")
                    return {**rec["result"], "idempotent": True}

        norm_ev = _validate_note_evidence_refs(engine.vault_root, norm, evidence_refs)

        if expected_sha256 is None:
            if abs_path.exists():
                raise RecordConflictError(f"expected_sha256 is null but file exists: {norm}")
            if content is None:
                raise StoreError("Creating a missing file with expected_sha256=null requires 'content'")
            new_text = content
            old_bytes: bytes | None = None
            before_sha: str | None = None
        else:
            if not abs_path.is_file():
                raise FileNotFoundError(f"Note does not exist: {norm}")
            old_bytes = abs_path.read_bytes()
            before_sha = sha256_bytes(old_bytes)
            if before_sha != expected_sha256:
                raise RecordConflictError(
                    f"SHA-256 mismatch for {norm}: expected {expected_sha256}, actual {before_sha}"
                )
            old_text = decode_strict_utf8(old_bytes)
            uses_crlf = "\r\n" in old_text
            if content is not None:
                new_text = content
            else:
                assert edits is not None
                cur = old_text
                for idx, item in enumerate(edits):
                    old_anchor = item.get("old")
                    new_part = item.get("new")
                    if not isinstance(old_anchor, str) or not isinstance(new_part, str):
                        raise StoreError(f"Edit #{idx} requires string 'old' and 'new'")
                    if old_anchor == "":
                        if len(old_bytes) == 0 and len(edits) == 1:
                            cur = new_part
                            continue
                        raise StoreError("Empty 'old' anchor is only allowed on an empty file with a single edit")
                    if uses_crlf:
                        norm_anchor = old_anchor.replace("\r\n", "\n")
                        cur_lf = cur.replace("\r\n", "\n")
                        count = cur_lf.count(norm_anchor)
                        if count != 1:
                            raise RecordConflictError(
                                f"Edit #{idx} anchor matched {count} times in {norm} (must match exactly once)"
                            )
                        cur = cur_lf.replace(norm_anchor, new_part.replace("\r\n", "\n"), 1).replace("\n", "\r\n")
                    else:
                        count = cur.count(old_anchor)
                        if count != 1:
                            raise RecordConflictError(
                                f"Edit #{idx} anchor matched {count} times in {norm} (must match exactly once)"
                            )
                        cur = cur.replace(old_anchor, new_part, 1)
                new_text = cur

        if not allow_secrets:
            finding = has_secret(new_text)
            if finding:
                raise StoreError(f"Secret blocked in edited note: {finding.kind}")

        new_bytes = new_text.encode("utf-8")
        after_sha = sha256_bytes(new_bytes)
        backup_path: str | None = None
        if old_bytes is not None:
            backup_path = str(save_preimage_backup(engine.vault_root, norm, old_bytes))

        atomic_write_bytes(abs_path, new_bytes)
        engine.sync()

        if session:
            WriteLog(engine.state_dir, engine.vault_root).record(
                session_key=session,
                harness=harness,
                kind="cli",
                rel_path=norm,
                before_sha256=before_sha,
                after_sha256=after_sha,
                backup_path=backup_path,
            )

        res = {
            "status": "edited",
            "source": norm,
            "before_sha256": before_sha,
            "sha256": after_sha,
            "evidence_refs": norm_ev,
        }
        if key:
            atomic_write_text(
                _idempotency_path(engine.vault_root, key),
                json.dumps(
                    {
                        "status": "committed",
                        "fingerprint": req_fingerprint,
                        "after_sha256": after_sha,
                        "created_at": time.time(),
                        "result": res,
                    },
                    ensure_ascii=False,
                ),
                private=True,
            )
        return res


def session_undo(engine: SyncEngine, session_key: str, *, apply: bool = False) -> dict[str, Any]:
    """Plan or apply restoration of notes written by a session using preimage backups."""
    wlog = WriteLog(engine.state_dir, engine.vault_root)
    rows = wlog.query(session_key=session_key)
    by_path: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_path.setdefault(r["rel_path"], []).append(r)

    plan: list[dict[str, Any]] = []
    for rel, entries in by_path.items():
        first = entries[0]
        last = entries[-1]
        norm, abs_path = resolve_vault_path(engine.vault_root, rel, must_exist=False)
        cur_sha = sha256_bytes(abs_path.read_bytes()) if abs_path.is_file() else None
        if cur_sha != last["after_sha256"]:
            plan.append({"source": norm, "action": "skip", "reason": "chain_break_modified_after_session"})
            continue
        if first["before_sha256"] is None:
            plan.append({"source": norm, "action": "archive_created", "reason": "created_by_session"})
            continue
        bak = Path(first["backup_path"]) if first.get("backup_path") else None
        if bak and bak.is_file() and sha256_bytes(bak.read_bytes()) == first["before_sha256"]:
            plan.append(
                {
                    "source": norm,
                    "action": "restore",
                    "target_sha256": first["before_sha256"],
                    "backup_path": str(bak),
                }
            )
        else:
            plan.append({"source": norm, "action": "skip", "reason": "backup_unavailable"})

    if not apply:
        return {"session": session_key, "applied": False, "items": plan}

    applied_count = 0
    with vault_writer_lock(engine.vault_root):
        for item in plan:
            if item["action"] == "restore":
                _, abs_path = resolve_vault_path(engine.vault_root, item["source"], must_exist=False)
                raw = Path(item["backup_path"]).read_bytes()
                atomic_write_bytes(abs_path, raw)
                item["restored"] = True
                applied_count += 1
        if applied_count:
            engine.sync()

    return {"session": session_key, "applied": True, "restored_count": applied_count, "items": plan}
