"""Local SQLite MemoryStore and multilingual Okapi BM25 + passage retrieval engine.

Design invariants (matching and extending avenoxbeyin V3):
- Local state lives OUTSIDE the vault (per-OS app state dir) so syncing the vault
  across Git/iCloud/Dropbox never corrupts SQLite.
- Strictly bound to canonical `vault_root` in `metadata.vault_root`; refuses another
  vault unless explicitly rebound with `--rebind-state`.
- Markdown files remain the single source of truth; source SHA-256 freshness is
  verified before serving context.
- Enforces visibility (`public`, `internal`, `private`), `kind: untrusted` isolation,
  `validity: rejected` exclusion for inferences/preferences, retired statuses across
  all supported languages, and stateless `supersedes` chains.
- Ranks using Okapi BM25 (`k1=1.5, b=0.75`) over multilingual stemmed tokens, with
  heading-aware passage retrieval in strict mode, character-budget packing, explicit
  abstention, `unmatched_terms`, typo `--near-name`, cross-lingual `--also`, and
  `Glossary.md` synonym expansion.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets as _secrets
import shutil
import sqlite3
import sys
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from my_brain.i18n.nlp import (
    expand_with_glossary,
    find_near_name,
    fold_text,
    is_retired_status,
    load_glossary,
    load_query_aliases,
    tokenize,
)
from my_brain.locking import ensure_private_dir, sha256_file
from my_brain.markdown import extract_updated_at, resolve_vault_path, split_passages
from my_brain.secrets import has_secret, is_sensitive_path


class StoreError(RuntimeError):
    """Base error for MemoryStore operations."""


class VaultBindingError(StoreError):
    """Raised when a state directory belongs to a different vault root."""


class RecordConflictError(StoreError):
    """Raised on conflicting IDs, stale revisions, or conflicting receipt payloads."""


VALID_VISIBILITIES = frozenset({"public", "internal", "private"})
DEFAULT_BUDGET_CHARS = 8000
DEFAULT_LIMIT = 5
BM25_K1 = 1.5
BM25_B = 0.75
STRICT_FLOOR = 0.20


def default_state_dir(vault_root: Path) -> Path:
    """Compute a per-vault local state directory outside the vault."""
    canonical = str(vault_root.resolve())
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "my-brain"
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local) / "my-brain"
    else:
        xdg = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        base = Path(xdg) / "my-brain"
    return base / f"vault-{digest}"


def resolve_state_dir(vault_root: Path, explicit_state: Path | None = None) -> Path:
    """Resolve state dir and reject placing it inside the vault."""
    root = vault_root.resolve()
    if explicit_state is not None:
        state = explicit_state.resolve()
    else:
        runtime_pin = root / ".my-brain-runtime.json"
        if runtime_pin.is_file():
            try:
                data = json.loads(runtime_pin.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("state"), str) and data["state"].strip():
                    state = Path(data["state"]).expanduser().resolve()
                else:
                    state = default_state_dir(root)
            except (OSError, ValueError):
                state = default_state_dir(root)
        else:
            state = default_state_dir(root)

    try:
        state.relative_to(root)
        raise StoreError(f"State directory must live outside the vault: {state}")
    except ValueError:
        pass
    return state


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class MemoryStore:
    """Vault-bound SQLite local index for records, revision events, and receipts."""

    def __init__(
        self,
        state_dir: Path,
        vault_root: Path,
        *,
        create: bool = True,
        reranker: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.vault_root = vault_root.resolve()
        self.state_dir = resolve_state_dir(self.vault_root, state_dir)
        self.db_path = self.state_dir / "memory.sqlite3"
        self.reranker = reranker
        if create:
            self.init()

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        if readonly:
            uri = f"file:{self.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        else:
            ensure_private_dir(self.state_dir)
            conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        if not readonly:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def init(self) -> dict[str, Any]:
        """Initialize the SQLite schema and bind it strictly to `self.vault_root`."""
        ensure_private_dir(self.state_dir)
        conn = self._connect()
        try:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    record_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_record ON events(record_id, sequence);
                CREATE TABLE IF NOT EXISTS hook_done_ledger (
                    event_hash TEXT PRIMARY KEY,
                    harness TEXT NOT NULL,
                    event_name TEXT NOT NULL,
                    archived_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_stat_cache (
                    rel_path TEXT PRIMARY KEY,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    ctime_ns INTEGER NOT NULL,
                    ino INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    seen_count INTEGER NOT NULL DEFAULT 1,
                    first_seen REAL NOT NULL
                );
                """
            )
            row = conn.execute("SELECT value FROM metadata WHERE key = 'vault_root'").fetchone()
            expected = str(self.vault_root)
            if row is None:
                conn.execute("INSERT INTO metadata(key, value) VALUES ('vault_root', ?)", (expected,))
                conn.execute(
                    "INSERT OR IGNORE INTO metadata(key, value) VALUES ('index_id', ?)",
                    (_secrets.token_hex(12),),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO metadata(key, value) VALUES ('created_at', ?)",
                    (_now_iso(),),
                )
            elif row["value"] != expected:
                conn.rollback()
                raise VaultBindingError(
                    f"Runtime belongs to another vault: {row['value']} (current: {expected})"
                )
            conn.commit()
            if os.name != "nt":
                try:
                    os.chmod(self.db_path, 0o600)
                except OSError:
                    pass
            return {
                "status": "initialized",
                "vault": expected,
                "state": str(self.state_dir),
                "db": str(self.db_path),
            }
        finally:
            conn.close()

    def rebind_vault(self, new_vault_root: Path) -> dict[str, Any]:
        """Explicitly rebind an existing state DB to a moved vault after creating a backup."""
        if not self.db_path.is_file():
            raise StoreError("Cannot rebind: database does not exist")
        backup = self.state_dir / "memory-before-rebind.sqlite3"
        shutil.copy2(self.db_path, backup)
        new_root = str(new_vault_root.resolve())
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO metadata(key, value) VALUES ('vault_root', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (new_root,),
            )
            conn.execute("DELETE FROM sync_stat_cache")
            conn.commit()
            self.vault_root = new_vault_root.resolve()
            return {"status": "rebound", "vault": new_root, "backup": str(backup)}
        finally:
            conn.close()

    def _check_binding(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT value FROM metadata WHERE key = 'vault_root'").fetchone()
        if row is not None and row["value"] != str(self.vault_root):
            raise VaultBindingError(
                f"Runtime belongs to another vault: {row['value']} (current: {self.vault_root})"
            )

    def get_metadata(self, key: str, default: str | None = None) -> str | None:
        if not self.db_path.is_file():
            return default
        conn = self._connect(readonly=True)
        try:
            row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default
        finally:
            conn.close()

    def set_metadata(self, key: str, value: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._check_binding(conn)
            conn.execute(
                "INSERT INTO metadata(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Record ingestion, updates, and event history
    # ------------------------------------------------------------------

    def normalize_record(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Validate and normalize a record payload against vault source rules."""
        rec_id = raw.get("id")
        text = raw.get("text")
        source = raw.get("source")
        if not isinstance(rec_id, str) or not rec_id.strip():
            raise StoreError("Record requires non-empty string 'id'")
        if not isinstance(text, str):
            raise StoreError("Record requires string 'text'")
        if not isinstance(source, str) or not source.strip():
            raise StoreError("Record requires non-empty string 'source'")

        norm_source, abs_path = resolve_vault_path(self.vault_root, source, must_exist=True)
        source_hash = raw.get("source_hash") or sha256_file(abs_path)

        visibility = str(raw.get("visibility") or "internal").strip().lower()
        if visibility not in VALID_VISIBILITIES:
            raise StoreError(f"Invalid visibility '{visibility}' (must be public, internal, or private)")

        supersedes = raw.get("supersedes")
        if supersedes is None:
            supersedes_list: list[str] = []
        elif isinstance(supersedes, str):
            supersedes_list = [supersedes]
        elif isinstance(supersedes, list):
            supersedes_list = [str(x) for x in supersedes if str(x).strip()]
        else:
            supersedes_list = []

        facts = raw.get("facts")
        if not isinstance(facts, dict):
            facts = {}

        aliases = raw.get("aliases")
        if isinstance(aliases, str):
            aliases_list = [aliases]
        elif isinstance(aliases, list):
            aliases_list = [str(a) for a in aliases if str(a).strip()]
        else:
            aliases_list = []

        tags = raw.get("tags")
        if isinstance(tags, str):
            tags_list = [tags]
        elif isinstance(tags, list):
            tags_list = [str(t) for t in tags if str(t).strip()]
        else:
            tags_list = []

        revision = raw.get("revision", 1)
        if not isinstance(revision, int) or revision < 1:
            revision = 1

        updated_at = raw.get("updated_at") or extract_updated_at(raw)

        record = dict(raw)
        record.update(
            {
                "id": rec_id.strip(),
                "text": text,
                "source": norm_source,
                "source_hash": source_hash,
                "kind": str(raw.get("kind") or "note").strip().lower(),
                "title": str(raw.get("title") or abs_path.stem),
                "project": str(raw["project"]).strip() if raw.get("project") else None,
                "status": str(raw["status"]).strip() if raw.get("status") is not None else None,
                "visibility": visibility,
                "revision": revision,
                "facts": facts,
                "aliases": aliases_list,
                "tags": tags_list,
                "supersedes": supersedes_list,
                "updated_at": updated_at,
                "validity": str(raw.get("validity") or "current").strip().lower(),
            }
        )
        return record

    def ingest(self, record: dict[str, Any]) -> dict[str, Any]:
        """Idempotently ingest a single source-backed record."""
        norm = self.normalize_record(record)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._check_binding(conn)
            existing = conn.execute("SELECT payload FROM records WHERE id = ?", (norm["id"],)).fetchone()
            if existing is not None:
                prev = json.loads(existing["payload"])
                if self._semantic_record_equal(prev, norm):
                    conn.commit()
                    return {"status": "unchanged", "record": prev}
                raise RecordConflictError(
                    f"Record ID '{norm['id']}' already exists with different content"
                )
            payload_json = json.dumps(norm, ensure_ascii=False, sort_keys=True)
            conn.execute("INSERT INTO records(id, payload) VALUES (?, ?)", (norm["id"], payload_json))
            conn.execute(
                "INSERT INTO events(record_id, event_type, created_at, payload) VALUES (?, 'ingest', ?, ?)",
                (norm["id"], _now_iso(), payload_json),
            )
            conn.commit()
            return {"status": "ingested", "record": norm}
        finally:
            conn.close()

    @staticmethod
    def _semantic_record_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
        keys = (
            "id", "text", "source", "source_hash", "kind", "title", "project",
            "status", "visibility", "revision", "facts", "aliases", "tags",
            "supersedes", "updated_at", "validity", "review_at", "due_at",
            "completion_contract", "completion_criterion", "evidence_refs",
            "rejected_reason", "rejected_at",
        )
        return all(a.get(k) == b.get(k) for k in keys)

    def get_record(self, record_id: str) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        conn = self._connect(readonly=True)
        try:
            row = conn.execute("SELECT payload FROM records WHERE id = ?", (record_id,)).fetchone()
            return json.loads(row["payload"]) if row else None
        finally:
            conn.close()

    def list_records(self) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute("SELECT payload FROM records ORDER BY id").fetchall()
            return [json.loads(r["payload"]) for r in rows]
        finally:
            conn.close()

    def history(self, record_id: str, *, audience: str = "internal") -> list[dict[str, Any]]:
        """Return ordered revision event snapshots for a record ID."""
        if not self.db_path.is_file():
            return []
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute(
                "SELECT sequence, event_type, created_at, payload FROM events "
                "WHERE record_id = ? ORDER BY sequence ASC",
                (record_id,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                payload = json.loads(r["payload"])
                if not self._visibility_allowed(payload.get("visibility", "internal"), audience):
                    continue
                if payload.get("kind") == "untrusted":
                    continue
                out.append(
                    {
                        "sequence": r["sequence"],
                        "event_type": r["event_type"],
                        "created_at": r["created_at"],
                        "record": payload,
                    }
                )
            return out
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Receipts
    # ------------------------------------------------------------------

    def submit_receipt(
        self,
        event_id: str,
        summary: str,
        refs: list[str],
        harness: str = "manual",
        *,
        links: list[str] | None = None,
        session: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently store a source-linked work receipt in the local index."""
        if not event_id or not isinstance(event_id, str):
            raise StoreError("Receipt requires non-empty event_id")
        if not summary or not isinstance(summary, str):
            raise StoreError("Receipt requires non-empty summary")
        if not refs:
            raise StoreError("Receipt requires at least one existing vault reference")
        finding = has_secret(summary)
        if finding:
            raise StoreError(f"Secret blocked in receipt summary: {finding.kind}")

        norm_refs: list[str] = []
        for ref in refs:
            norm, _ = resolve_vault_path(self.vault_root, ref, must_exist=True)
            if norm not in norm_refs:
                norm_refs.append(norm)

        clean_summary = summary.replace("\r\n", "\n").replace("\r", "\n")
        clean_links = list(links or [])
        receipt_obj = {
            "event_id": event_id,
            "summary": clean_summary,
            "refs": norm_refs,
            "links": clean_links,
            "harness": harness or "manual",
            "session": session,
            "created_at": created_at or _now_iso(),
        }

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._check_binding(conn)
            existing = conn.execute("SELECT payload FROM receipts WHERE id = ?", (event_id,)).fetchone()
            if existing is not None:
                prev = json.loads(existing["payload"])
                prev_sum = str(prev.get("summary", "")).replace("\r\n", "\n").replace("\r", "\n")
                if (
                    prev_sum == clean_summary
                    and list(prev.get("refs", [])) == norm_refs
                    and list(prev.get("links", [])) == clean_links
                ):
                    conn.commit()
                    return {"status": "replayed", "receipt": prev}
                raise RecordConflictError(
                    f"Receipt '{event_id}' already exists with different summary/refs"
                )
            conn.execute(
                "INSERT INTO receipts(id, payload) VALUES (?, ?)",
                (event_id, json.dumps(receipt_obj, ensure_ascii=False, sort_keys=True)),
            )
            conn.commit()
            return {"status": "recorded", "receipt": receipt_obj}
        finally:
            conn.close()

    def list_receipts(self) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute("SELECT payload FROM receipts").fetchall()
            items = [json.loads(r["payload"]) for r in rows]
            items.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
            return items
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Supersedes, Validity, Freshness & Eligibility Gates
    # ------------------------------------------------------------------

    @staticmethod
    def _visibility_allowed(visibility: str, audience: str) -> bool:
        vis = (visibility or "internal").lower()
        aud = (audience or "internal").lower()
        if aud == "public":
            return vis == "public"
        if aud == "internal":
            return vis in ("public", "internal")
        if aud == "private":
            return vis in ("public", "internal", "private")
        raise StoreError(f"Unsupported audience: {audience}")

    @staticmethod
    def _is_rejected_inference(record: dict[str, Any]) -> bool:
        kind = str(record.get("kind") or "note").lower()
        if kind not in ("inference", "preference"):
            return False
        if str(record.get("validity") or "current").lower() == "rejected":
            return True
        if str(record.get("status") or "").strip().lower() == "rejected":
            return True
        return False

    def resolve_supersedes(self, records: list[dict[str, Any]]) -> tuple[set[str], list[dict[str, str]]]:
        """Compute retired record IDs and ineffective `supersedes` diagnostics."""
        trusted = [r for r in records if str(r.get("kind") or "note").lower() != "untrusted"]
        by_id = {r["id"]: r for r in trusted}
        by_source: dict[str, dict[str, Any]] = {}
        by_basename: dict[str, list[dict[str, Any]]] = {}
        for r in trusted:
            src = unicodedata.normalize("NFC", str(r.get("source") or ""))
            by_source[src.lower()] = r
            if src.lower().endswith(".md"):
                by_source[src[:-3].lower()] = r
            base = Path(src).name.lower()
            by_basename.setdefault(base, []).append(r)
            stem = Path(src).stem.lower()
            by_basename.setdefault(stem, []).append(r)

        retired: set[str] = set()
        issues: list[dict[str, str]] = []
        for r in trusted:
            for raw_ref in r.get("supersedes") or []:
                ref = unicodedata.normalize("NFC", str(raw_ref).strip())
                if ref.startswith("[[") and ref.endswith("]]"):
                    ref = ref[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
                if not ref:
                    continue
                target: dict[str, Any] | None = None
                low = ref.lower()
                if ref in by_id:
                    target = by_id[ref]
                elif low in by_source:
                    target = by_source[low]
                elif (low + ".md") in by_source:
                    target = by_source[low + ".md"]
                else:
                    cands = by_basename.get(low, [])
                    uniq = {c["id"]: c for c in cands}
                    if len(uniq) == 1:
                        target = next(iter(uniq.values()))
                    elif len(uniq) > 1:
                        issues.append({"source": r["source"], "value": ref, "reason": "ambiguous"})
                        continue
                if target is None:
                    issues.append({"source": r["source"], "value": ref, "reason": "not_found"})
                elif target["id"] == r["id"]:
                    issues.append({"source": r["source"], "value": ref, "reason": "self_reference"})
                else:
                    retired.add(target["id"])
        return retired, issues

    def _source_is_fresh(self, record: dict[str, Any]) -> bool:
        try:
            _, abs_path = resolve_vault_path(self.vault_root, record["source"], must_exist=True)
            return sha256_file(abs_path) == record.get("source_hash")
        except (OSError, ValueError):
            return False

    def eligible_records(
        self,
        *,
        project: str | None = None,
        audience: str = "internal",
        statuses: list[str] | None = None,
        strict: bool = False,
        verify_freshness: bool = True,
    ) -> tuple[list[dict[str, Any]], int]:
        """Filter trusted, visible, non-superseded, non-rejected, source-fresh records."""
        all_records = self.list_records()
        retired_ids, _ = self.resolve_supersedes(all_records)
        wanted_statuses = {fold_text(s).split()[0] for s in statuses if s.strip()} if statuses else None

        eligible: list[dict[str, Any]] = []
        stale_count = 0
        for rec in all_records:
            if str(rec.get("kind") or "note").lower() == "untrusted":
                continue
            if not self._visibility_allowed(rec.get("visibility", "internal"), audience):
                continue
            if self._is_rejected_inference(rec):
                continue
            if rec["id"] in retired_ids:
                continue
            if is_sensitive_path(str(rec.get("source") or "")):
                continue
            if project is not None:
                if (rec.get("project") or "").lower() != project.lower():
                    continue
            if strict:
                src_low = str(rec.get("source") or "").lower()
                if src_low.startswith(("daily/", "receipts/", "900-archive/", "📦 900-archive/")):
                    continue

            status = rec.get("status")
            if wanted_statuses is not None:
                if not status:
                    if rec.get("kind") != "task" and "active" in wanted_statuses:
                        pass
                    else:
                        continue
                else:
                    first = fold_text(str(status)).split()
                    if not first or first[0] not in wanted_statuses:
                        continue
            else:
                if is_retired_status(status):
                    continue

            if verify_freshness and not self._source_is_fresh(rec):
                stale_count += 1
                continue

            eligible.append(rec)

        return eligible, stale_count

    # ------------------------------------------------------------------
    # Multilingual Okapi BM25 + Heading-Aware Passage Retrieval
    # ------------------------------------------------------------------

    def retrieve(
        self,
        query: str,
        *,
        project: str | None = None,
        audience: str = "internal",
        statuses: list[str] | None = None,
        limit: int = DEFAULT_LIMIT,
        budget_chars: int = DEFAULT_BUDGET_CHARS,
        strict: bool = False,
        near_name: bool = False,
        also_query: str | None = None,
        use_glossary: bool = False,
        exclude_ids: set[str] | None = None,
        harness: str = "cli",
    ) -> dict[str, Any]:
        """Retrieve source-backed records using multilingual BM25 + optional passage mode."""
        if not query or not query.strip():
            return self._empty_response(query, harness=harness, budget_chars=budget_chars)

        eligible, stale_count = self.eligible_records(
            project=project,
            audience=audience,
            statuses=statuses,
            strict=strict,
            verify_freshness=True,
        )
        if exclude_ids:
            eligible = [r for r in eligible if r["id"] not in exclude_ids]

        if not eligible:
            res = self._empty_response(query, harness=harness, budget_chars=budget_chars)
            res["stale_count"] = stale_count
            return res

        primary_ranked, corrected_terms, primary_q_terms = self._rank_records(
            query,
            eligible,
            project=project,
            strict=strict,
            near_name=near_name,
            use_glossary=use_glossary and not strict,
        )

        # Dual-wording cross-lingual lookup (--also)
        also_q_terms: list[str] = []
        if also_query and also_query.strip():
            also_ranked, _, also_q_terms = self._rank_records(
                also_query,
                eligible,
                project=project,
                strict=strict,
                near_name=near_name,
                use_glossary=use_glossary and not strict,
            )
            merged: list[tuple[float, dict[str, Any], str | None]] = []
            seen_ids: set[str] = set()
            max_len = max(len(primary_ranked), len(also_ranked))
            for i in range(max_len):
                for lst in (primary_ranked, also_ranked):
                    if i < len(lst):
                        item = lst[i]
                        if item[1]["id"] not in seen_ids:
                            seen_ids.add(item[1]["id"])
                            merged.append(item)
            ranked = merged
        else:
            ranked = primary_ranked

        if not ranked:
            res = self._empty_response(query, harness=harness, budget_chars=budget_chars)
            res["stale_count"] = stale_count
            res["unmatched_terms"] = sorted(set(primary_q_terms))
            if also_q_terms:
                res["also_unmatched_terms"] = sorted(set(also_q_terms))
            return res

        # Optional pluggable reranker (opt-in, never required)
        if self.reranker is not None:
            try:
                reranked_recs = self.reranker(query, [r for _, r, _ in ranked])
                by_id = {r["id"]: (sc, r, hp) for sc, r, hp in ranked}
                ranked = [by_id[r["id"]] for r in reranked_recs if r["id"] in by_id]
            except Exception:
                pass

        packed, citations, used_chars, truncated, omitted = self._pack_budget(
            ranked, limit=limit, budget_chars=budget_chars
        )

        # Compute unmatched_terms against actually delivered text + metadata
        delivered_vocab: set[str] = set()
        for rec in packed:
            delivered_vocab.update(self._record_tokens(rec))
        unmatched = sorted({t for t in primary_q_terms if t not in delivered_vocab})

        result: dict[str, Any] = {
            "harness": harness,
            "query": query,
            "records": packed,
            "citations": citations,
            "abstained": len(packed) == 0,
            "truncated": truncated,
            "omitted_count": omitted,
            "stale_count": stale_count,
            "budget_chars": budget_chars,
            "used_chars": used_chars,
            "unmatched_terms": unmatched,
        }
        if corrected_terms:
            result["corrected_terms"] = corrected_terms
        if also_q_terms:
            result["also_unmatched_terms"] = sorted({t for t in also_q_terms if t not in delivered_vocab})
        return result

    def _record_tokens(self, rec: dict[str, Any]) -> list[str]:
        parts = [
            str(rec.get("title") or ""),
            str(rec.get("source") or ""),
            " ".join(str(a) for a in (rec.get("aliases") or [])),
            " ".join(str(t) for t in (rec.get("tags") or [])),
            " ".join(f"{k} {v}" for k, v in (rec.get("facts") or {}).items()),
            str(rec.get("text") or ""),
        ]
        return tokenize(" ".join(parts), remove_stopwords=True, stem=True)

    def _rank_records(
        self,
        query: str,
        eligible: list[dict[str, Any]],
        *,
        project: str | None,
        strict: bool,
        near_name: bool,
        use_glossary: bool,
    ) -> tuple[list[tuple[float, dict[str, Any], str | None]], dict[str, str], list[str]]:
        raw_q_terms = tokenize(query, remove_stopwords=True, stem=True)
        if project:
            proj_tokens = set(tokenize(project, remove_stopwords=True, stem=True))
            filtered = [t for t in raw_q_terms if t not in proj_tokens]
            if filtered:
                raw_q_terms = filtered

        if not raw_q_terms:
            return [], {}, []

        # Query aliases (dictation/multilingual shortcuts) & optional near-name typo correction
        aliases = load_query_aliases(self.vault_root) if not strict else {}
        corrected: dict[str, str] = {}
        effective_terms = list(raw_q_terms)

        # Build visible title/alias vocabulary for --near-name
        name_vocab: list[str] = []
        if near_name and not strict:
            for rec in eligible:
                name_vocab.extend(tokenize(str(rec.get("title") or ""), remove_stopwords=False, stem=False))
                for al in rec.get("aliases") or []:
                    name_vocab.extend(tokenize(str(al), remove_stopwords=False, stem=False))

        for raw_word in tokenize(query, remove_stopwords=True, stem=False):
            if raw_word in aliases:
                target = aliases[raw_word]
                corrected[raw_word] = target
                effective_terms.extend(tokenize(target, remove_stopwords=True, stem=True))
            elif near_name and not strict and len(raw_word) >= 5:
                near = find_near_name(raw_word, name_vocab, max_dist=2)
                if near:
                    corrected[raw_word] = near
                    effective_terms.extend(tokenize(near, remove_stopwords=True, stem=True))

        # Cross-lingual glossary synonym expansion (explicit context only)
        synonym_terms: list[str] = []
        if use_glossary:
            groups = load_glossary(self.vault_root)
            synonym_terms = expand_with_glossary(query, groups)

        # Document frequencies for Okapi BM25
        doc_tokens: list[Counter[str]] = []
        doc_lens: list[int] = []
        df: Counter[str] = Counter()
        for rec in eligible:
            toks = self._record_tokens(rec)
            c = Counter(toks)
            doc_tokens.append(c)
            doc_lens.append(len(toks))
            for term in c:
                df[term] += 1

        n_docs = len(eligible)
        avgdl = (sum(doc_lens) / n_docs) if n_docs else 1.0
        q_unique = list(dict.fromkeys(effective_terms))
        syn_unique = [t for t in dict.fromkeys(synonym_terms) if t not in q_unique]

        def idf(term: str) -> float:
            freq = df.get(term, 0)
            return math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))

        scored: list[tuple[float, str, dict[str, Any], str | None]] = []

        for rec, tf_map, dl in zip(eligible, doc_tokens, doc_lens):
            if strict:
                # Heading-aware passage retrieval
                best_passage_score = 0.0
                best_passage_text: str | None = None
                best_heading: str | None = None
                meta_prefix = " ".join([
                    str(rec.get("title") or ""),
                    " ".join(str(a) for a in (rec.get("aliases") or [])),
                ])
                passages = split_passages(str(rec.get("text") or ""))
                if not passages:
                    passages = []
                cov_denom = max(1, min(len(q_unique), 4))
                for p in passages:
                    ptoks = Counter(tokenize(f"{meta_prefix} {p.heading_path} {p.text}", remove_stopwords=True, stem=True))
                    matched = sum(1 for t in q_unique if ptoks.get(t, 0) > 0)
                    if matched == 0:
                        continue
                    coverage = matched / cov_denom
                    if coverage < STRICT_FLOOR:
                        continue
                    p_len = max(1, sum(ptoks.values()))
                    bm = 0.0
                    for t in q_unique:
                        f = ptoks.get(t, 0)
                        if f > 0:
                            bm += idf(t) * (f * (BM25_K1 + 1.0)) / (f + BM25_K1 * (1.0 - BM25_B + BM25_B * p_len / max(avgdl, 1.0)))
                    score = bm * (0.5 + 0.5 * coverage)
                    if score > best_passage_score:
                        best_passage_score = score
                        best_passage_text = p.text
                        best_heading = p.heading_path or None
                if best_passage_score > 0.0 and best_passage_text is not None:
                    rec_copy = dict(rec)
                    rec_copy["text"] = best_passage_text
                    if best_heading:
                        rec_copy["heading_path"] = best_heading
                    scored.append((best_passage_score, str(rec.get("updated_at") or ""), rec_copy, best_heading))
            else:
                direct_bm25 = 0.0
                matched_direct = 0
                for t in q_unique:
                    f = tf_map.get(t, 0)
                    if f > 0:
                        matched_direct += 1
                        direct_bm25 += idf(t) * (f * (BM25_K1 + 1.0)) / (
                            f + BM25_K1 * (1.0 - BM25_B + BM25_B * dl / max(avgdl, 1.0))
                        )
                syn_bm25 = 0.0
                if matched_direct == 0 and syn_unique and not str(rec.get("source") or "").lower().endswith(("glossary.md", "sozluk.md")):
                    for t in syn_unique:
                        f = tf_map.get(t, 0)
                        if f > 0:
                            syn_bm25 += 0.35 * idf(t) * (f * (BM25_K1 + 1.0)) / (
                                f + BM25_K1 * (1.0 - BM25_B + BM25_B * dl / max(avgdl, 1.0))
                            )
                total = direct_bm25 if matched_direct > 0 else syn_bm25
                if total > 0.0:
                    # Slight boost when query matches title directly
                    title_toks = set(tokenize(str(rec.get("title") or ""), remove_stopwords=True, stem=True))
                    if any(t in title_toks for t in q_unique):
                        total *= 1.15
                    scored.append((total, str(rec.get("updated_at") or ""), rec, None))

        scored.sort(key=lambda item: (round(item[0], 6), item[1], item[2]["id"]), reverse=True)
        return [(s, r, hp) for s, _, r, hp in scored], corrected, raw_q_terms

    @staticmethod
    def _pack_budget(
        ranked: list[tuple[float, dict[str, Any], str | None]],
        *,
        limit: int,
        budget_chars: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, bool, int]:
        packed: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        used = 0
        truncated = False
        omitted = 0

        for idx, (score, rec, heading_path) in enumerate(ranked):
            if len(packed) >= limit:
                omitted = len(ranked) - idx
                break
            entry = {
                "id": rec["id"],
                "title": rec.get("title"),
                "source": rec["source"],
                "kind": rec.get("kind"),
                "project": rec.get("project"),
                "status": rec.get("status"),
                "visibility": rec.get("visibility"),
                "revision": rec.get("revision"),
                "updated_at": rec.get("updated_at"),
                "facts": rec.get("facts") or {},
                "score": round(score, 4),
                "text": rec.get("text") or "",
            }
            if heading_path:
                entry["heading_path"] = heading_path

            serialized_len = len(json.dumps(entry, ensure_ascii=False))
            if used + serialized_len <= budget_chars:
                packed.append(entry)
                citations.append({"id": rec["id"], "source": rec["source"], "revision": rec.get("revision", 1)})
                used += serialized_len
            else:
                remaining = budget_chars - used
                # Keep metadata and clip text if enough room remains
                overhead = serialized_len - len(entry["text"])
                avail_text = remaining - overhead - 32
                if avail_text >= 80:
                    entry["text"] = entry["text"][:avail_text].rstrip() + "\n...[truncated]"
                    entry["text_truncated"] = True
                    truncated = True
                    packed.append(entry)
                    citations.append({"id": rec["id"], "source": rec["source"], "revision": rec.get("revision", 1)})
                    used += len(json.dumps(entry, ensure_ascii=False))
                else:
                    omitted += 1
                    truncated = True

        return packed, citations, used, truncated, omitted

    @staticmethod
    def _empty_response(query: str, *, harness: str, budget_chars: int) -> dict[str, Any]:
        return {
            "harness": harness,
            "query": query,
            "records": [],
            "citations": [],
            "abstained": True,
            "truncated": False,
            "omitted_count": 0,
            "stale_count": 0,
            "budget_chars": budget_chars,
            "used_chars": 0,
            "unmatched_terms": [],
        }

    def snapshot_context(
        self,
        *,
        audience: str = "internal",
        budget_chars: int = 6000,
        limit: int = 5,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Return recent active/waiting tasks and current notes without inventing state."""
        eligible, stale_count = self.eligible_records(
            project=project, audience=audience, strict=False, verify_freshness=True
        )
        selected: list[dict[str, Any]] = []
        for rec in eligible:
            kind = str(rec.get("kind") or "note").lower()
            status = str(rec.get("status") or "").strip().lower()
            if kind == "task":
                if status in ("active", "waiting", "in_progress", "blocked"):
                    selected.append(rec)
            else:
                selected.append(rec)

        selected.sort(key=lambda r: (str(r.get("updated_at") or ""), r["id"]), reverse=True)
        ranked = [(1.0, r, None) for r in selected]
        packed, citations, used, truncated, omitted = self._pack_budget(
            ranked, limit=limit, budget_chars=budget_chars
        )
        latest_receipts = self.list_receipts()[:3]
        return {
            "records": packed,
            "citations": citations,
            "latest_receipts": latest_receipts,
            "stale_count": stale_count,
            "truncated": truncated,
            "omitted_count": omitted,
            "used_chars": used,
            "budget_chars": budget_chars,
        }

    # ------------------------------------------------------------------
    # Event Retention & Compaction
    # ------------------------------------------------------------------

    def compact_state(self, *, dry_run: bool = False, keep_per_record: int = 10, max_age_days: int = 30) -> dict[str, Any]:
        """Prune old event snapshots beyond retention while keeping latest per record."""
        if not self.db_path.is_file():
            return {"status": "absent", "prunable_events": 0, "pruned_events": 0}

        cutoff_ts = time.time() - max_age_days * 86400
        cutoff_iso = datetime.fromtimestamp(cutoff_ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        conn = self._connect(readonly=dry_run)
        try:
            max_seq_row = conn.execute("SELECT MAX(sequence) AS m FROM events").fetchone()
            max_seq = max_seq_row["m"] if max_seq_row and max_seq_row["m"] is not None else 0
            rows = conn.execute(
                "SELECT sequence, record_id, created_at FROM events ORDER BY record_id, sequence DESC"
            ).fetchall()

            to_delete: list[int] = []
            counts: dict[str, int] = {}
            for r in rows:
                seq = int(r["sequence"])
                if seq == max_seq:
                    continue
                rid = str(r["record_id"])
                c = counts.get(rid, 0) + 1
                counts[rid] = c
                if c == 1:
                    continue  # Always keep newest snapshot of every record
                if c > keep_per_record or str(r["created_at"]) < cutoff_iso:
                    to_delete.append(seq)

            if dry_run:
                return {
                    "status": "dry_run",
                    "prunable_events": len(to_delete),
                    "pruned_events": 0,
                    "db_bytes": self.db_path.stat().st_size,
                }

            conn.execute("BEGIN IMMEDIATE")
            if to_delete:
                conn.executemany("DELETE FROM events WHERE sequence = ?", [(s,) for s in to_delete])
            conn.commit()
            conn.execute("VACUUM")
            return {
                "status": "compacted",
                "prunable_events": len(to_delete),
                "pruned_events": len(to_delete),
                "db_bytes": self.db_path.stat().st_size,
            }
        finally:
            conn.close()
