"""Pending user observations ledger, learning candidates, and note usage feedback.

Implements avenoxbeyin's consent-first memory capture pipeline:
- `observation add`: stores pending reading (`tendency`, `reaction`, `correction`)
  + exact user quote in private machine-local `state/observations.jsonl` (max 50),
  never visible in vault context until explicitly approved with confirm code.
- `observation approve ID --confirm CODE`: promotes approved reading into
  `notes/observations/ID.md` as `kind: inference`, `validity: current`.
- `observation reject ID --reason TEXT`: marks rejected locally; never enters vault.
- `learn stage|list|clear`: stages learning candidates before distillation.
- `feedback`: tracks note deliveries, citations, and `ok`/`wrong`/`stale` votes
  bound to exact note revision/hash in local `state/note-usage.sqlite3`.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_brain.locking import atomic_write_text, ensure_private_dir
from my_brain.notes import note_create
from my_brain.secrets import has_secret
from my_brain.store import StoreError
from my_brain.sync import SyncEngine

VALID_OBS_TYPES = frozenset({"tendency", "reaction", "correction"})
VALID_FEEDBACK = frozenset({"ok", "wrong", "stale"})
MAX_PENDING_OBSERVATIONS = 50


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class ObservationLedger:
    """Private local JSONL ledger for pending user observations."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = ensure_private_dir(state_dir)
        self.path = self.state_dir / "observations.jsonl"

    def _load_all(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        items: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
            except ValueError:
                continue
        return items

    def _save_all(self, items: list[dict[str, Any]]) -> None:
        body = "".join(json.dumps(it, ensure_ascii=False) + "\n" for it in items)
        atomic_write_text(self.path, body, private=True)

    def add(self, *, obs_type: str, text: str, quote: str, session: str = "cli") -> dict[str, Any]:
        if obs_type not in VALID_OBS_TYPES:
            raise StoreError(f"Observation type must be one of {sorted(VALID_OBS_TYPES)}")
        clean_text = " ".join(text.split()).strip()
        clean_quote = " ".join(quote.split()).strip()
        if not (1 <= len(clean_text) <= 300):
            raise StoreError("Observation text must be 1-300 characters")
        if not (1 <= len(clean_quote) <= 500):
            raise StoreError("Observation quote must be 1-500 characters")

        for field_name, val in (("text", clean_text), ("quote", clean_quote)):
            finding = has_secret(val)
            if finding:
                raise StoreError(f"Secret blocked in observation {field_name}: {finding.kind}")

        digest = hashlib.sha256(f"{obs_type}|{clean_text}|{clean_quote}".encode("utf-8")).hexdigest()
        obs_id = f"obs-{digest[:10]}"
        confirm = digest[10:16].upper()

        items = self._load_all()
        for existing in items:
            if existing.get("id") == obs_id:
                return {"status": "existing", "observation": existing}

        pending_count = sum(1 for it in items if it.get("status") == "pending")
        if pending_count >= MAX_PENDING_OBSERVATIONS:
            raise StoreError(f"Maximum {MAX_PENDING_OBSERVATIONS} pending observations reached; approve or reject some first")

        entry = {
            "id": obs_id,
            "type": obs_type,
            "text": clean_text,
            "quote": clean_quote,
            "session": session,
            "confirm": confirm,
            "status": "pending",
            "created_at": _now_iso(),
        }
        items.append(entry)
        self._save_all(items)
        return {"status": "added", "observation": entry}

    def list_items(self, *, include_all: bool = False) -> list[dict[str, Any]]:
        items = self._load_all()
        if include_all:
            return items
        return [it for it in items if it.get("status") == "pending"]

    def approve(self, engine: SyncEngine, obs_id: str, confirm: str) -> dict[str, Any]:
        items = self._load_all()
        target = next((it for it in items if it.get("id") == obs_id), None)
        if target is None:
            raise StoreError(f"Unknown observation ID: {obs_id}")
        if target.get("status") == "approved":
            return {"status": "already_approved", "observation": target}
        if target.get("status") == "rejected":
            raise StoreError(f"Observation '{obs_id}' was already rejected")
        if str(target.get("confirm", "")).upper() != confirm.strip().upper():
            raise StoreError("Confirm code mismatch")

        # Fresh secret check before promoting to vault
        finding = has_secret(f"{target['text']}\n{target['quote']}")
        if finding:
            raise StoreError(f"Secret blocked on observation approval: {finding.kind}")

        rel_path = f"notes/observations/{obs_id}.md"
        now = _now_iso()
        body = (
            f"# Observation: {target['type']}\n\n"
            f"**Reading:** {target['text']}\n\n"
            f"> {target['quote']}\n"
        )
        note_res = note_create(
            engine,
            rel_path,
            body,
            metadata={
                "id": obs_id,
                "kind": "inference",
                "validity": "current",
                "visibility": "internal",
                "observation_type": target["type"],
                "approved_at": now,
                "updated_at": now,
            },
        )
        target["status"] = "approved"
        target["approved_at"] = now
        target["source"] = rel_path
        self._save_all(items)
        return {"status": "approved", "observation": target, "note": note_res}

    def reject(self, obs_id: str, reason: str) -> dict[str, Any]:
        if not reason or not reason.strip():
            raise StoreError("Rejection requires a non-empty --reason")
        items = self._load_all()
        target = next((it for it in items if it.get("id") == obs_id), None)
        if target is None:
            raise StoreError(f"Unknown observation ID: {obs_id}")
        if target.get("status") == "rejected":
            return {"status": "already_rejected", "observation": target}
        if target.get("status") == "approved":
            raise StoreError(f"Observation '{obs_id}' was already approved; edit its note with validity: rejected instead")
        target["status"] = "rejected"
        target["rejected_reason"] = reason.strip()
        target["rejected_at"] = _now_iso()
        self._save_all(items)
        return {"status": "rejected", "observation": target}


class LearningQueue:
    """Local staging queue for learning candidates prior to distillation."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = ensure_private_dir(state_dir)
        self.path = self.state_dir / "learning-candidates.json"

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def stage(self, *, title: str, summary: str, project: str | None = None, session: str = "cli") -> dict[str, Any]:
        finding = has_secret(f"{title}\n{summary}")
        if finding:
            raise StoreError(f"Secret blocked in learning candidate: {finding.kind}")
        items = self._load()
        cid = "learn-" + hashlib.sha256(f"{title}|{summary}".encode("utf-8")).hexdigest()[:10]
        if any(it.get("id") == cid for it in items):
            return {"status": "existing", "id": cid}
        entry = {
            "id": cid,
            "title": title.strip(),
            "summary": summary.strip(),
            "project": project,
            "session": session,
            "staged_at": _now_iso(),
        }
        items.append(entry)
        atomic_write_text(self.path, json.dumps(items, ensure_ascii=False, indent=2), private=True)
        return {"status": "staged", "candidate": entry}

    def list_items(self) -> list[dict[str, Any]]:
        return self._load()

    def clear(self, candidate_id: str | None = None) -> dict[str, Any]:
        items = self._load()
        if candidate_id:
            remaining = [it for it in items if it.get("id") != candidate_id]
        else:
            remaining = []
        removed = len(items) - len(remaining)
        atomic_write_text(self.path, json.dumps(remaining, ensure_ascii=False, indent=2), private=True)
        return {"removed": removed, "remaining": len(remaining)}


class NoteUsageStore:
    """Machine-local `state/note-usage.sqlite3` tracking deliveries, citations, and feedback."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = ensure_private_dir(state_dir)
        self.db_path = self.state_dir / "note-usage.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=3.0)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS note_stats (
                record_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                deliveries INTEGER NOT NULL DEFAULT 0,
                citations INTEGER NOT NULL DEFAULT 0,
                ok_count INTEGER NOT NULL DEFAULT 0,
                wrong_count INTEGER NOT NULL DEFAULT 0,
                stale_count INTEGER NOT NULL DEFAULT 0,
                last_version_hash TEXT,
                last_negative_label TEXT,
                last_negative_hash TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        return conn

    def record_delivery(self, record: dict[str, Any]) -> None:
        if record.get("visibility") == "private" or record.get("kind") == "untrusted":
            return
        try:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO note_stats(record_id, source, deliveries, last_version_hash, updated_at)
                    VALUES (?, ?, 1, ?, ?)
                    ON CONFLICT(record_id) DO UPDATE SET
                        source = excluded.source,
                        deliveries = deliveries + 1,
                        last_version_hash = excluded.last_version_hash,
                        updated_at = excluded.updated_at
                    """,
                    (record["id"], record["source"], record.get("source_hash"), _now_iso()),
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

    def record_feedback(self, engine: SyncEngine, target: str, verdict: str) -> dict[str, Any]:
        if verdict not in VALID_FEEDBACK:
            raise StoreError(f"Feedback verdict must be one of {sorted(VALID_FEEDBACK)}")

        # Match record by ID or vault-relative path
        records = engine.store.list_records()
        matched = [r for r in records if r["id"] == target or r["source"] == target]
        if len(matched) != 1:
            raise StoreError(f"Could not uniquely match record '{target}' (found {len(matched)})")
        rec = matched[0]
        if rec.get("visibility") == "private" or rec.get("kind") == "untrusted":
            raise StoreError("Feedback is not recorded for private or untrusted notes")

        col = {"ok": "ok_count", "wrong": "wrong_count", "stale": "stale_count"}[verdict]
        neg_label = None if verdict == "ok" else verdict
        neg_hash = None if verdict == "ok" else rec.get("source_hash")
        now = _now_iso()

        conn = self._connect()
        try:
            conn.execute(
                f"""
                INSERT INTO note_stats(record_id, source, {col}, last_version_hash, last_negative_label, last_negative_hash, updated_at)
                VALUES (?, ?, 1, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO UPDATE SET
                    source = excluded.source,
                    {col} = {col} + 1,
                    last_version_hash = excluded.last_version_hash,
                    last_negative_label = excluded.last_negative_label,
                    last_negative_hash = excluded.last_negative_hash,
                    updated_at = excluded.updated_at
                """,
                (rec["id"], rec["source"], rec.get("source_hash"), neg_label, neg_hash, now),
            )
            conn.commit()
            row = dict(conn.execute("SELECT * FROM note_stats WHERE record_id = ?", (rec["id"],)).fetchone())
            return {"status": "recorded", "verdict": verdict, "stats": row}
        finally:
            conn.close()

    def flagged_notes(self, engine: SyncEngine) -> list[dict[str, Any]]:
        """List notes where (wrong + stale) > ok and the note is still active & eligible."""
        if not self.db_path.is_file():
            return []
        eligible, _ = engine.store.eligible_records(audience="internal", verify_freshness=False)
        elig_map = {r["id"]: r for r in eligible}
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM note_stats WHERE (wrong_count + stale_count) > ok_count ORDER BY (wrong_count + stale_count) DESC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                if d["record_id"] in elig_map:
                    out.append(d)
            return out
        finally:
            conn.close()

    def version_warning(self, record: dict[str, Any]) -> str | None:
        """Return 'wrong' or 'stale' if the exact current source hash has an open negative vote."""
        if not self.db_path.is_file():
            return None
        try:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT last_negative_label, last_negative_hash FROM note_stats WHERE record_id = ?",
                    (record["id"],),
                ).fetchone()
                if row and row["last_negative_label"] and row["last_negative_hash"] == record.get("source_hash"):
                    return str(row["last_negative_label"])
            finally:
                conn.close()
        except sqlite3.Error:
            pass
        return None
