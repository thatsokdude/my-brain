"""Markdown-to-SQLite SyncEngine, strict tasks, idempotent receipts, and projections.

Markdown files are always authoritative. `SyncEngine.sync()` scans the vault,
validates UTF-8/frontmatter/paths, quarantines duplicate IDs (fail-closed),
updates the derived SQLite projection in one transaction, and maintains
deterministic daily/outcomes receipt views.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_brain.locking import (
    atomic_write_text,
    save_preimage_backup,
    sha256_bytes,
    sha256_file,
    vault_writer_lock,
)
from my_brain.markdown import (
    DEFAULT_SKIP_DIRS,
    DEFAULT_SKIP_FILES,
    MarkdownError,
    decode_strict_utf8,
    extract_updated_at,
    parse_markdown,
    render_markdown,
    resolve_vault_path,
)
from my_brain.secrets import has_secret, is_sensitive_path, redact_url_secrets
from my_brain.store import (
    MemoryStore,
    RecordConflictError,
    StoreError,
    resolve_state_dir,
)

_TASK_UPDATE_ALLOWED_KEYS = frozenset({
    "status", "title", "project", "priority", "due_at", "review_at",
    "visibility", "facts", "tags", "aliases", "supersedes",
    "completion_contract", "completion_criterion", "evidence_refs",
})
_VALID_TASK_STATUSES = frozenset({"active", "waiting", "in_progress", "blocked", "done", "cancelled"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _today_local() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _receipt_hash(event_id: str) -> str:
    return hashlib.sha256(event_id.encode("utf-8")).hexdigest()


def _path_based_id(rel_path: str) -> str:
    return "note:" + hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:16]


def _task_id_present_in_text(task_id: str, text: str) -> bool:
    """Verify exact task ID appears as a standalone token in the first 1 MiB of text."""
    sample = unicodedata.normalize("NFC", text[: 1024 * 1024])
    needle = unicodedata.normalize("NFC", task_id)
    # Must not be immediately preceded or followed by word char, dot, or hyphen
    pattern = re.compile(rf"(?<![\w.\-]){re.escape(needle)}(?![\w.\-])")
    return bool(pattern.search(sample))


class SyncEngine:
    """Explicit, synchronous Markdown <-> SQLite engine."""

    def __init__(
        self,
        vault_root: Path,
        state_dir: Path | None = None,
        *,
        create: bool = True,
    ) -> None:
        self.vault_root = vault_root.resolve()
        self.state_dir = resolve_state_dir(self.vault_root, state_dir)
        self.store = MemoryStore(self.state_dir, self.vault_root, create=create)

    def _excluded_dirs(self) -> set[str]:
        excluded = set(DEFAULT_SKIP_DIRS)
        cfg = self.state_dir / "index.json"
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                for name in data.get("excluded_dirs") or []:
                    if isinstance(name, str) and name.strip():
                        excluded.add(name.strip())
            except (OSError, ValueError):
                pass
        return excluded

    def _iter_vault_markdown(self) -> list[tuple[str, Path]]:
        excluded = self._excluded_dirs()
        results: list[tuple[str, Path]] = []
        root = self.vault_root
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d not in excluded and not (Path(dirpath) / d).is_symlink()
            )
            for fname in sorted(filenames):
                if not fname.lower().endswith(".md") or fname.startswith("."):
                    continue
                if fname in DEFAULT_SKIP_FILES:
                    continue
                full = Path(dirpath) / fname
                if full.is_symlink() or not full.is_file():
                    continue
                rel = full.relative_to(root).as_posix()
                if rel.startswith(("receipts/", "daily/v3/", "knowledge/v3/outcomes.md", "knowledge/outcomes.md")):
                    continue
                results.append((rel, full))
        return results

    def sync(self, *, full: bool = False) -> dict[str, Any]:
        """Synchronize all Markdown notes and receipt sources into SQLite."""
        self.store.init()
        warnings: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []

        scanned_by_id: dict[str, list[dict[str, Any]]] = {}
        files = self._iter_vault_markdown()

        for rel, full_path in files:
            try:
                raw_bytes = full_path.read_bytes()
                digest = sha256_bytes(raw_bytes)
                text = decode_strict_utf8(raw_bytes)
                parsed = parse_markdown(text, fallback_title=full_path.stem)
            except (OSError, MarkdownError) as exc:
                warnings.append({"source": rel, "warning": str(exc)})
                continue

            if parsed.warnings:
                warnings.append({"source": rel, "warning": "; ".join(parsed.warnings)})
                # Never silently discard malformed frontmatter
                continue

            meta = parsed.metadata
            if meta.get("generated") is True or str(meta.get("kind") or "").lower() == "receipt":
                continue

            rec_id = str(meta.get("id") or _path_based_id(rel)).strip()
            visibility = str(meta.get("visibility") or "internal").strip().lower()
            if visibility not in ("public", "internal", "private"):
                warnings.append({"source": rel, "warning": f"invalid_visibility:{visibility}"})
                continue

            kind = str(meta.get("kind") or "note").strip().lower()
            if kind in ("inference", "preference") and str(meta.get("validity") or "").lower() == "rejected":
                if not meta.get("rejected_reason") or not meta.get("rejected_at"):
                    warnings.append({"source": rel, "warning": "rejected_missing_reason_or_date"})

            record: dict[str, Any] = {
                "id": rec_id,
                "source": rel,
                "source_hash": digest,
                "text": parsed.body.strip(),
                "title": parsed.title or full_path.stem,
                "kind": kind,
                "project": str(meta["project"]).strip() if meta.get("project") else None,
                "status": str(meta["status"]).strip() if meta.get("status") is not None else None,
                "visibility": visibility,
                "revision": int(meta["revision"]) if isinstance(meta.get("revision"), int) and meta["revision"] >= 1 else 1,
                "facts": meta.get("facts") if isinstance(meta.get("facts"), dict) else {},
                "aliases": meta.get("aliases") if isinstance(meta.get("aliases"), list) else ([meta["aliases"]] if isinstance(meta.get("aliases"), str) else []),
                "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else ([meta["tags"]] if isinstance(meta.get("tags"), str) else []),
                "supersedes": meta.get("supersedes") if isinstance(meta.get("supersedes"), list) else ([meta["supersedes"]] if isinstance(meta.get("supersedes"), str) else []),
                "updated_at": extract_updated_at(meta),
                "validity": str(meta.get("validity") or "current").strip().lower(),
                "review_at": meta.get("review_at"),
                "due_at": meta.get("due_at"),
                "priority": meta.get("priority"),
                "completion_contract": meta.get("completion_contract"),
                "completion_criterion": meta.get("completion_criterion"),
                "evidence_refs": meta.get("evidence_refs") if isinstance(meta.get("evidence_refs"), list) else [],
                "rejected_reason": meta.get("rejected_reason"),
                "rejected_at": meta.get("rejected_at"),
                "wikilinks": parsed.wikilinks,
                "mdlinks": parsed.mdlinks,
                "has_secret": bool(has_secret(parsed.body)),
            }
            scanned_by_id.setdefault(rec_id, []).append(record)

        # Quarantine duplicate IDs (fail-closed)
        valid_records: dict[str, dict[str, Any]] = {}
        for rec_id, group in scanned_by_id.items():
            if len(group) > 1:
                conflicts.append(
                    {
                        "kind": "duplicate_id",
                        "id": rec_id,
                        "sources": [g["source"] for g in group],
                    }
                )
            else:
                valid_records[rec_id] = group[0]

        # Sync receipts directory & respect .forgotten tombstones
        receipts_synced, receipt_warnings = self._sync_receipt_sources()
        warnings.extend(receipt_warnings)

        # Apply projection in one SQLite transaction
        indexed = 0
        updated = 0
        deleted = 0
        now_iso = _now_iso()
        conn = self.store._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self.store._check_binding(conn)
            existing_rows = conn.execute("SELECT id, payload FROM records").fetchall()
            existing = {r["id"]: json.loads(r["payload"]) for r in existing_rows}

            for rec_id, rec in valid_records.items():
                prev = existing.get(rec_id)
                if prev is None:
                    payload_json = json.dumps(rec, ensure_ascii=False, sort_keys=True)
                    conn.execute("INSERT INTO records(id, payload) VALUES (?, ?)", (rec_id, payload_json))
                    conn.execute(
                        "INSERT INTO events(record_id, event_type, created_at, payload) VALUES (?, 'ingest', ?, ?)",
                        (rec_id, now_iso, payload_json),
                    )
                    indexed += 1
                else:
                    # Effective revision advances if source changed even without frontmatter bump
                    if prev.get("source_hash") != rec.get("source_hash"):
                        prev_rev = int(prev.get("revision") or 1)
                        rec["revision"] = max(int(rec.get("revision") or 1), prev_rev + 1)
                    if not self.store._semantic_record_equal(prev, rec):
                        payload_json = json.dumps(rec, ensure_ascii=False, sort_keys=True)
                        conn.execute("UPDATE records SET payload = ? WHERE id = ?", (payload_json, rec_id))
                        conn.execute(
                            "INSERT INTO events(record_id, event_type, created_at, payload) VALUES (?, 'update', ?, ?)",
                            (rec_id, now_iso, payload_json),
                        )
                        updated += 1

            for old_id, old_rec in existing.items():
                if old_id not in valid_records:
                    conn.execute("DELETE FROM records WHERE id = ?", (old_id,))
                    conn.execute(
                        "INSERT INTO events(record_id, event_type, created_at, payload) VALUES (?, 'delete', ?, ?)",
                        (old_id, now_iso, json.dumps(old_rec, ensure_ascii=False, sort_keys=True)),
                    )
                    deleted += 1

            conn.execute(
                "INSERT INTO metadata(key, value) VALUES ('last_sync_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (now_iso,),
            )
            conn.commit()
        finally:
            conn.close()

        _, supersedes_issues = self.store.resolve_supersedes(list(valid_records.values()))

        status = "succeeded"
        if conflicts:
            status = "conflict"
        elif warnings:
            status = "degraded"

        return {
            "status": status,
            "total_records": len(valid_records),
            "indexed": indexed,
            "updated": updated,
            "deleted": deleted,
            "receipts_synced": receipts_synced,
            "warnings": warnings[:50],
            "warning_count": len(warnings),
            "conflicts": conflicts[:20],
            "supersedes_issues": supersedes_issues[:20],
            "synced_at": now_iso,
        }

    def _sync_receipt_sources(self) -> tuple[int, list[dict[str, Any]]]:
        receipts_dir = self.vault_root / "receipts"
        warnings: list[dict[str, Any]] = []
        if not receipts_dir.is_dir():
            return 0, warnings

        forgotten_hashes = {
            p.stem.lower()
            for p in receipts_dir.glob("*.forgotten")
            if p.is_file() and not p.is_symlink()
        }

        conn = self.store._connect()
        synced = 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            # Remove forgotten receipts from index
            if forgotten_hashes:
                rows = conn.execute("SELECT id FROM receipts").fetchall()
                for r in rows:
                    if _receipt_hash(r["id"]) in forgotten_hashes:
                        conn.execute("DELETE FROM receipts WHERE id = ?", (r["id"],))
                        warnings.append(
                            {
                                "source": f"receipts/{_receipt_hash(r['id'])}.forgotten",
                                "warning": "receipt_forgotten_by_marker",
                            }
                        )

            for md_file in sorted(receipts_dir.glob("*.md")):
                if md_file.is_symlink() or not md_file.is_file():
                    continue
                if md_file.stem.lower() in forgotten_hashes:
                    continue
                try:
                    parsed = parse_markdown(decode_strict_utf8(md_file.read_bytes()))
                except (OSError, MarkdownError) as exc:
                    warnings.append({"source": f"receipts/{md_file.name}", "warning": str(exc)})
                    continue
                meta = parsed.metadata
                event_id = meta.get("event_id")
                if not isinstance(event_id, str) or not event_id.strip():
                    continue
                if _receipt_hash(event_id) in forgotten_hashes:
                    continue
                receipt_obj = {
                    "event_id": event_id,
                    "summary": parsed.body.strip(),
                    "refs": list(meta.get("refs") or []),
                    "links": list(meta.get("links") or []),
                    "harness": str(meta.get("client") or meta.get("harness") or "manual"),
                    "session": meta.get("session"),
                    "created_at": meta.get("created_at") or _now_iso(),
                }
                existing = conn.execute("SELECT id FROM receipts WHERE id = ?", (event_id,)).fetchone()
                if existing is None:
                    conn.execute(
                        "INSERT INTO receipts(id, payload) VALUES (?, ?)",
                        (event_id, json.dumps(receipt_obj, ensure_ascii=False, sort_keys=True)),
                    )
                    synced += 1
            conn.commit()
        finally:
            conn.close()
        return synced, warnings

    # ------------------------------------------------------------------
    # Tasks (Optimistic concurrency + Strict Completion Contracts)
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        task_id: str,
        title: str,
        body: str = "",
        source: str | None = None,
        project: str | None = None,
        status: str = "active",
        priority: str | None = None,
        due_at: str | None = None,
        visibility: str = "internal",
        completion_contract: str | None = None,
        completion_criterion: str | None = None,
        evidence_refs: list[str] | None = None,
        facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a canonical task Markdown file with strict validation and sync."""
        if not task_id or not task_id.strip():
            raise StoreError("Task requires non-empty id")
        task_id = task_id.strip()
        if status not in _VALID_TASK_STATUSES:
            raise StoreError(f"Invalid task status '{status}'")
        finding = has_secret(f"{title}\n{body}")
        if finding:
            raise StoreError(f"Secret blocked in task content: {finding.kind}")

        safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", task_id).strip("-") or "task"
        rel = source or f"tasks/{safe_slug}.md"
        norm_rel, abs_path = resolve_vault_path(self.vault_root, rel, must_exist=False)

        norm_evidence = self._validate_task_evidence(
            task_id=task_id,
            task_source=norm_rel,
            contract=completion_contract,
            criterion=completion_criterion,
            status=status,
            evidence_refs=evidence_refs or [],
        )

        meta: dict[str, Any] = {
            "id": task_id,
            "kind": "task",
            "title": title.strip() or task_id,
            "revision": 1,
            "status": status,
            "visibility": visibility,
            "updated_at": _now_iso(),
        }
        if project:
            meta["project"] = project
        if priority:
            meta["priority"] = priority
        if due_at:
            meta["due_at"] = due_at
        if facts:
            meta["facts"] = facts
        if completion_contract:
            meta["completion_contract"] = completion_contract
        if completion_criterion:
            meta["completion_criterion"] = completion_criterion
        if norm_evidence:
            meta["evidence_refs"] = norm_evidence

        content = render_markdown(meta, body or f"# {meta['title']}\n")

        with vault_writer_lock(self.vault_root):
            if abs_path.exists():
                raise RecordConflictError(f"Task source already exists: {norm_rel}")
            atomic_write_text(abs_path, content)
            self.sync()

        return {"status": "created", "id": task_id, "source": norm_rel, "revision": 1}

    def update_task(self, task_id: str, expected_revision: int, changes: dict[str, Any]) -> dict[str, Any]:
        """Atomically update task metadata with optimistic concurrency & strict contract checks."""
        if not isinstance(changes, dict) or not changes:
            raise StoreError("changes must be a non-empty object")
        bad_keys = set(changes) - _TASK_UPDATE_ALLOWED_KEYS
        if bad_keys:
            raise StoreError(f"Unsupported task update fields: {sorted(bad_keys)}")
        if "status" in changes and changes["status"] not in _VALID_TASK_STATUSES:
            raise StoreError(f"Invalid task status: {changes['status']}")

        with vault_writer_lock(self.vault_root):
            self.sync()
            current = self.store.get_record(task_id)
            if current is None:
                raise StoreError(f"Task not found: {task_id}")
            if current.get("kind") != "task":
                raise StoreError(f"Record '{task_id}' is not a task (kind={current.get('kind')})")
            cur_rev = int(current.get("revision") or 1)
            if cur_rev != expected_revision:
                raise RecordConflictError(
                    f"Revision conflict for '{task_id}': expected {expected_revision}, actual {cur_rev}"
                )

            norm_rel, abs_path = resolve_vault_path(self.vault_root, current["source"], must_exist=True)
            old_bytes = abs_path.read_bytes()
            if sha256_bytes(old_bytes) != current.get("source_hash"):
                raise RecordConflictError(f"Source file changed on disk during update: {norm_rel}")

            parsed = parse_markdown(decode_strict_utf8(old_bytes))
            meta = dict(parsed.metadata)
            existing_contract = meta.get("completion_contract")
            existing_criterion = meta.get("completion_criterion")
            new_contract = changes.get("completion_contract", existing_contract)
            new_criterion = changes.get("completion_criterion", existing_criterion)
            new_status = changes.get("status", meta.get("status", "active"))

            # Strict completion contract invariants
            if existing_contract == "strict" and new_contract != "strict":
                raise StoreError("Cannot remove an existing strict completion_contract")
            if new_status == "done" and new_contract == "strict":
                if existing_contract != "strict":
                    raise StoreError("Cannot opt into strict contract in the same update that closes a task")
                if "completion_criterion" in changes and changes["completion_criterion"] != existing_criterion:
                    raise StoreError("Cannot change completion_criterion in the same update that marks task done")

            merged_evidence = changes.get("evidence_refs", meta.get("evidence_refs") or [])
            norm_evidence = self._validate_task_evidence(
                task_id=task_id,
                task_source=norm_rel,
                contract=new_contract,
                criterion=new_criterion,
                status=new_status,
                evidence_refs=merged_evidence,
            )

            next_rev = cur_rev + 1
            meta.update(changes)
            meta["id"] = task_id
            meta["kind"] = "task"
            meta["revision"] = next_rev
            meta["updated_at"] = _now_iso()
            if norm_evidence or "evidence_refs" in changes:
                meta["evidence_refs"] = norm_evidence

            save_preimage_backup(self.vault_root, norm_rel, old_bytes)
            new_text = render_markdown(meta, parsed.body)
            atomic_write_text(abs_path, new_text)
            self.sync()

            verified = self.store.get_record(task_id)
            if not verified or int(verified.get("revision") or 0) != next_rev:
                raise StoreError(f"Post-write verification failed for task {task_id}")
            return {
                "status": "updated",
                "id": task_id,
                "source": norm_rel,
                "revision": next_rev,
                "task_status": verified.get("status"),
            }

    def _validate_task_evidence(
        self,
        *,
        task_id: str,
        task_source: str,
        contract: str | None,
        criterion: str | None,
        status: str,
        evidence_refs: list[str],
    ) -> list[str]:
        if contract is not None and contract != "strict":
            raise StoreError(f"Unsupported completion_contract: {contract}")
        if contract == "strict" and (not isinstance(criterion, str) or not criterion.strip()):
            raise StoreError("Strict tasks require a non-empty completion_criterion")

        norm_refs: list[str] = []
        seen_resolved: set[Path] = set()
        task_resolved = (self.vault_root / task_source).resolve()

        for raw in evidence_refs:
            if not isinstance(raw, str) or not raw.strip():
                raise StoreError("Invalid empty evidence_ref")
            norm, abs_path = resolve_vault_path(self.vault_root, raw, must_exist=True)
            if is_sensitive_path(norm):
                raise StoreError(f"Sensitive path cannot be cited as evidence: {norm}")
            if abs_path == task_resolved:
                raise StoreError("Task cannot cite itself as completion evidence")
            if abs_path in seen_resolved:
                raise StoreError(f"Duplicate evidence_ref: {norm}")
            seen_resolved.add(abs_path)

            # Implausible future mtime guard (>48h ahead)
            if abs_path.stat().st_mtime > time.time() + 48 * 3600:
                raise StoreError(f"Evidence file mtime is implausibly in the future: {norm}")

            if contract == "strict" and status == "done":
                ev_text = decode_strict_utf8(abs_path.read_bytes())
                if not _task_id_present_in_text(task_id, ev_text):
                    raise StoreError(
                        f"Strict evidence '{norm}' must reference exact task ID '{task_id}'"
                    )
            norm_refs.append(norm)

        if contract == "strict" and status == "done" and not norm_refs:
            raise StoreError("Strict task cannot move to 'done' without at least one valid evidence_ref")
        return norm_refs

    # ------------------------------------------------------------------
    # Deterministic Receipts & Daily / Outcomes Projections
    # ------------------------------------------------------------------

    def receipt(
        self,
        *,
        event_id: str,
        summary: str,
        refs: list[str],
        harness: str = "manual",
        links: list[str] | None = None,
        session: str | None = None,
    ) -> dict[str, Any]:
        """Write a deterministic receipt Markdown source, index it, and update views."""
        if not event_id or not event_id.strip():
            raise StoreError("Receipt requires non-empty event_id")
        if not summary or not summary.strip():
            raise StoreError("Receipt requires non-empty summary")
        if not refs:
            raise StoreError("Receipt requires at least one vault reference")

        finding = has_secret(summary)
        if finding:
            raise StoreError(f"Secret blocked in receipt summary: {finding.kind}")

        clean_links: list[str] = []
        for url in links or []:
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                raise StoreError(f"Receipt link must be http(s): {url}")
            if redact_url_secrets(url):
                raise StoreError("Secret or credentials blocked in receipt link")
            clean_links.append(url)

        norm_refs: list[str] = []
        for ref in refs:
            norm, _ = resolve_vault_path(self.vault_root, ref, must_exist=True)
            if norm not in norm_refs:
                norm_refs.append(norm)

        digest = _receipt_hash(event_id)
        receipts_dir = self.vault_root / "receipts"
        if (receipts_dir / f"{digest}.forgotten").exists():
            raise RecordConflictError(f"Receipt '{event_id}' was previously forgotten (tombstone present)")

        created_at = _now_iso()
        store_res = self.store.submit_receipt(
            event_id=event_id,
            summary=summary,
            refs=norm_refs,
            harness=harness,
            links=clean_links,
            session=session,
            created_at=created_at,
        )

        rel_source = f"receipts/{digest}.md"
        abs_source = self.vault_root / rel_source
        if store_res["status"] == "recorded" and not abs_source.exists():
            meta = {
                "event_id": event_id,
                "kind": "receipt",
                "harness": harness,
                "session": session,
                "refs": norm_refs,
                "links": clean_links,
                "created_at": store_res["receipt"]["created_at"],
                "generated": True,
            }
            atomic_write_text(abs_source, render_markdown(meta, summary.replace("\r\n", "\n") + "\n"))

        self._refresh_receipt_views()
        return {
            "status": store_res["status"],
            "event_id": event_id,
            "hash": digest,
            "source": rel_source,
            "receipt": store_res["receipt"],
        }

    def _refresh_receipt_views(self) -> None:
        """Regenerate deterministic daily/v3/YYYY-MM-DD.md and knowledge/outcomes.md views."""
        receipts = self.store.list_receipts()
        by_day: dict[str, list[dict[str, Any]]] = {}
        for r in receipts:
            ts = str(r.get("created_at") or "")
            day = ts[:10] if len(ts) >= 10 else _today_local()
            by_day.setdefault(day, []).append(r)

        for day, items in by_day.items():
            lines = [
                f"# Daily Outcomes — {day}",
                "",
                "<!-- Generated by My Brain from source-backed receipts. -->",
                "",
            ]
            for r in items:
                refs_fmt = ", ".join(f"`{ref}`" for ref in (r.get("refs") or []))
                lines.append(f"- **{r['event_id']}** ({r.get('harness', 'manual')}): {r['summary']}")
                if refs_fmt:
                    lines.append(f"  - Refs: {refs_fmt}")
                for link in r.get("links") or []:
                    lines.append(f"  - Link: {link}")
            rel = f"daily/v3/{day}.md"
            meta = {"generated": True, "kind": "receipt", "day": day}
            atomic_write_text(self.vault_root / rel, render_markdown(meta, "\n".join(lines) + "\n"))

        # Outcomes summary (latest 50)
        out_lines = [
            "# Recent Outcomes",
            "",
            "<!-- Generated by My Brain from source-backed receipts (agent-authored claims). -->",
            "",
        ]
        for r in receipts[:50]:
            day = str(r.get("created_at") or "")[:10]
            refs_fmt = ", ".join(f"`{ref}`" for ref in (r.get("refs") or []))
            out_lines.append(f"- `{day}` **{r['event_id']}** ({r.get('harness', 'manual')}): {r['summary']} [{refs_fmt}]")
        meta = {"generated": True, "kind": "receipt"}
        atomic_write_text(
            self.vault_root / "knowledge" / "outcomes.md",
            render_markdown(meta, "\n".join(out_lines) + "\n"),
        )

    def receipt_forget(
        self,
        *,
        event_id: str | None = None,
        receipt_hash: str | None = None,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Preview or apply logical deletion of one receipt + write .forgotten tombstone."""
        if not event_id and not receipt_hash:
            raise StoreError("Supply --event-id or --hash")
        digest = receipt_hash.lower() if receipt_hash else _receipt_hash(event_id or "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise StoreError(f"Invalid SHA-256 receipt hash: {digest}")

        rel_source = f"receipts/{digest}.md"
        abs_source = self.vault_root / rel_source
        tombstone = self.vault_root / f"receipts/{digest}.forgotten"

        matching_ids: list[str] = []
        for r in self.store.list_receipts():
            if _receipt_hash(r["event_id"]) == digest:
                matching_ids.append(r["event_id"])

        preview = {
            "hash": digest,
            "source": rel_source,
            "source_exists": abs_source.is_file(),
            "tombstone_exists": tombstone.is_file(),
            "indexed_rows": len(matching_ids),
            "applied": False,
        }
        if not apply:
            return preview

        if abs_source.is_file() and not abs_source.is_symlink():
            abs_source.unlink()
        atomic_write_text(tombstone, "")

        if matching_ids:
            conn = self.store._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany("DELETE FROM receipts WHERE id = ?", [(rid,) for rid in matching_ids])
                conn.commit()
            finally:
                conn.close()

        self._refresh_receipt_views()
        preview["applied"] = True
        preview["tombstone_exists"] = True
        return preview
