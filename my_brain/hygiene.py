"""Vault health checkup (doctor), lint, MOC generator, audit, triage, recap, and selftest.

Provides read-only diagnostics and maintenance utilities modeled after
avenoxbeyin's reliability checks, upgraded with a 0-100 health score and
multilingual reporting.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from my_brain import __version__
from my_brain.companion import read_companion_summary
from my_brain.i18n.nlp import fold_text, is_retired_status, tokenize
from my_brain.locking import atomic_write_text, sha256_file
from my_brain.markdown import render_markdown, resolve_vault_path
from my_brain.observations import NoteUsageStore, ObservationLedger
from my_brain.secrets import is_sensitive_path
from my_brain.sync import SyncEngine

_DATE_PREFIX_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def _parse_calendar_date(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or (s.startswith("{{") and s.endswith("}}")):
        return None
    m = _DATE_PREFIX_RE.match(s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _build_link_index(records: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_path: dict[str, dict[str, Any]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        src = unicodedata.normalize("NFC", str(r.get("source") or ""))
        low = src.lower()
        by_path[low] = r
        if low.endswith(".md"):
            by_path[low[:-3]] = r
        stem = Path(src).stem.lower()
        by_name.setdefault(stem, []).append(r)
        by_name.setdefault(Path(src).name.lower(), []).append(r)
    return by_path, by_name


def _resolve_link(target: str, by_path: dict[str, dict[str, Any]], by_name: dict[str, list[dict[str, Any]]]) -> tuple[str, dict[str, Any] | None]:
    norm = unicodedata.normalize("NFC", target.strip()).replace("\\", "/")
    low = norm.lower()
    if low in by_path:
        return "ok", by_path[low]
    if (low + ".md") in by_path:
        return "ok", by_path[low + ".md"]
    cands = by_name.get(low, [])
    uniq = {c["id"]: c for c in cands}
    if len(uniq) == 1:
        return "ok", next(iter(uniq.values()))
    if len(uniq) > 1:
        return "ambiguous", None
    return "broken", None


def lint_vault(engine: SyncEngine) -> dict[str, Any]:
    """Check vault notes for broken wikilinks, ambiguous links, orphans, and graph stats."""
    records = engine.store.list_records()
    by_path, by_name = _build_link_index(records)

    broken_links: list[dict[str, str]] = []
    ambiguous_links: list[dict[str, str]] = []
    inbound_count: dict[str, int] = {r["id"]: 0 for r in records}
    edges: list[dict[str, str]] = []

    for r in records:
        if r.get("visibility") == "private":
            continue
        links = list(r.get("wikilinks") or []) + list(r.get("mdlinks") or [])
        for raw_link in links:
            status, target = _resolve_link(str(raw_link), by_path, by_name)
            if status == "ok" and target is not None:
                if target["id"] != r["id"]:
                    inbound_count[target["id"]] = inbound_count.get(target["id"], 0) + 1
                    edges.append({"from": r["source"], "to": target["source"]})
            elif status == "ambiguous":
                ambiguous_links.append({"source": r["source"], "link": str(raw_link)})
            else:
                broken_links.append({"source": r["source"], "link": str(raw_link)})

    orphans = [
        r["source"]
        for r in records
        if inbound_count.get(r["id"], 0) == 0
        and not r.get("wikilinks")
        and r.get("visibility") != "private"
        and not str(r.get("source") or "").startswith(("850-Companion/", "🔮 850-Companion/", "000-Inbox/", "📥 000-Inbox/"))
    ]

    return {
        "total_notes": len(records),
        "total_edges": len(edges),
        "broken_links": broken_links[:50],
        "broken_link_count": len(broken_links),
        "ambiguous_links": ambiguous_links[:20],
        "orphans": orphans[:50],
        "orphan_count": len(orphans),
        "edges": edges[:500],
    }


def generate_moc(engine: SyncEngine, *, output_rel: str = "knowledge/MOC.md", project: str | None = None) -> dict[str, Any]:
    """Generate or update an Obsidian Map of Content (MOC) grouping active notes by project/folder."""
    eligible, _ = engine.store.eligible_records(project=project, audience="internal", verify_freshness=False)
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in eligible:
        key = r.get("project") or Path(r["source"]).parent.as_posix() or "root"
        groups.setdefault(key, []).append(r)

    title = f"Map of Content — {project}" if project else "Map of Content"
    lines = [f"# {title}", "", f"_Generated by My Brain v{__version__}_", ""]
    for group_name in sorted(groups):
        lines.append(f"## {group_name}")
        lines.append("")
        for rec in sorted(groups[group_name], key=lambda x: (str(x.get("title") or ""), x["source"])):
            stem = Path(rec["source"]).stem
            badge = f" `[{rec['kind']}]`" if rec.get("kind") and rec["kind"] != "note" else ""
            status = f" ({rec['status']})" if rec.get("status") else ""
            lines.append(f"- [[{stem}|{rec.get('title') or stem}]]{badge}{status} — `{rec['source']}`")
        lines.append("")

    norm, abs_path = resolve_vault_path(engine.vault_root, output_rel, must_exist=False)
    meta = {
        "id": f"moc-{fold_text(project or 'root').replace(' ', '-')}",
        "kind": "moc",
        "title": title,
        "visibility": "internal",
        "generated": True,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    atomic_write_text(abs_path, render_markdown(meta, "\n".join(lines)))
    return {"status": "generated", "source": norm, "groups": len(groups), "notes": len(eligible)}


def audit_memory(engine: SyncEngine, *, target_source: str | None = None) -> dict[str, Any]:
    """Read-only memory audit: detects high-overlap notes and possible status contradictions."""
    eligible, stale_count = engine.store.eligible_records(audience="internal", verify_freshness=True)
    # Exclude archive/template folders
    filtered = [
        r for r in eligible
        if not any(part in str(r["source"]).lower() for part in ("archive", "arsiv", "template"))
    ]

    token_sets: dict[str, set[str]] = {
        r["id"]: set(tokenize(f"{r.get('title', '')} {r.get('text', '')}", remove_stopwords=True, stem=True))
        for r in filtered
    }

    overlaps: list[dict[str, Any]] = []
    contradictions: list[dict[str, Any]] = []

    for i in range(len(filtered)):
        a = filtered[i]
        if target_source and a["source"] != target_source:
            continue
        ta = token_sets[a["id"]]
        if len(ta) < 4:
            continue
        for j in range(i + 1 if not target_source else 0, len(filtered)):
            if i == j:
                continue
            b = filtered[j]
            tb = token_sets[b["id"]]
            if len(tb) < 4:
                continue
            inter = len(ta & tb)
            union = len(ta | tb)
            jaccard = inter / union if union else 0.0
            if jaccard >= 0.45:
                overlaps.append(
                    {
                        "source_a": a["source"],
                        "source_b": b["source"],
                        "similarity": round(jaccard, 3),
                        "shared_terms": sorted(ta & tb)[:10],
                    }
                )
                if a.get("status") and b.get("status") and a["status"] != b["status"]:
                    contradictions.append(
                        {
                            "source_a": a["source"],
                            "status_a": a["status"],
                            "source_b": b["source"],
                            "status_b": b["status"],
                            "similarity": round(jaccard, 3),
                        }
                    )

    return {
        "scanned_notes": len(filtered),
        "stale_count": stale_count,
        "overlaps": sorted(overlaps, key=lambda x: x["similarity"], reverse=True)[:25],
        "status_contradictions": contradictions[:20],
        "advisory_only": True,
    }


def triage_vault(engine: SyncEngine, *, digest_days: int = 7) -> dict[str, Any]:
    """Read-only memory triage: weekly knowledge digest, due `review_at` notes, and companion status."""
    eligible, stale_count = engine.store.eligible_records(audience="internal", verify_freshness=True)
    today = date.today()
    cutoff = today - timedelta(days=max(1, digest_days))

    recent_knowledge: list[dict[str, Any]] = []
    review_due: list[dict[str, Any]] = []
    review_invalid: list[dict[str, Any]] = []

    for r in eligible:
        src = str(r.get("source") or "")
        if not src.startswith(("knowledge/v3/", "knowledge/outcomes.md")) and src not in ("knowledge/index.md", "knowledge/log.md"):
            upd = _parse_calendar_date(r.get("updated_at"))
            if upd and upd >= cutoff and r.get("kind") in ("note", "decision", "concept", "inference", "knowledge"):
                recent_knowledge.append({"id": r["id"], "source": src, "title": r.get("title"), "updated_at": r.get("updated_at")})

        raw_review = r.get("review_at")
        if raw_review is not None and str(raw_review).strip():
            d = _parse_calendar_date(raw_review)
            if d is None:
                if not (isinstance(raw_review, str) and raw_review.strip().startswith("{{")):
                    review_invalid.append({"source": src, "review_at": str(raw_review)})
            elif d <= today:
                review_due.append({"id": r["id"], "source": src, "title": r.get("title"), "review_at": d.isoformat(), "days_overdue": (today - d).days})

    review_due.sort(key=lambda x: x["review_at"])
    comp = read_companion_summary(engine.vault_root)

    return {
        "digest_days": digest_days,
        "stale_count": stale_count,
        "recent_knowledge": recent_knowledge[:30],
        "review": {
            "due": review_due[:20],
            "due_total": len(review_due),
            "invalid": review_invalid[:20],
        },
        "companion": {
            "status": comp["status"],
            "files": sorted(comp["files"].keys()),
            "unreadable_sources": comp["unreadable_sources"],
        },
    }


def recap(
    engine: SyncEngine,
    *,
    days: int = 7,
    limit: int = 20,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, Any]:
    """On-demand activity recap over dated receipts (agent-authored outcome claims)."""
    engine.sync()
    receipts = engine.store.list_receipts()

    today = date.today()
    start_day = _parse_calendar_date(since) if since else (today - timedelta(days=max(1, days) - 1))
    end_day = _parse_calendar_date(until) if until else today

    entries: list[dict[str, Any]] = []
    refs_withheld = 0
    for r in receipts:
        d = _parse_calendar_date(r.get("created_at"))
        if d is None:
            continue
        if start_day and d < start_day:
            continue
        if end_day and d > end_day:
            continue

        visible_refs: list[str] = []
        for ref in r.get("refs") or []:
            if is_sensitive_path(str(ref)):
                refs_withheld += 1
                continue
            try:
                norm, _ = resolve_vault_path(engine.vault_root, str(ref), must_exist=True)
                visible_refs.append(norm)
            except Exception:
                refs_withheld += 1

        entries.append(
            {
                "event_id": r["event_id"],
                "date": d.isoformat(),
                "created_at": r.get("created_at"),
                "harness": r.get("harness"),
                "summary": r.get("summary"),
                "refs": visible_refs,
                "links": r.get("links") or [],
            }
        )
        if len(entries) >= limit:
            break

    return {
        "since": start_day.isoformat() if start_day else None,
        "until": end_day.isoformat() if end_day else None,
        "count": len(entries),
        "refs_withheld": refs_withheld,
        "entries": entries,
    }


def doctor(engine: SyncEngine) -> dict[str, Any]:
    """Comprehensive My Brain health checkup with a 0-100 score and actionable diagnostics."""
    score = 100
    issues: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    db_exists = engine.store.db_path.is_file()
    if not db_exists:
        score -= 40
        issues.append({"code": "db_missing", "message": "Local SQLite index not initialized. Run `my-brain init` and `my-brain sync`."})

    records = engine.store.list_records() if db_exists else []
    receipts = engine.store.list_receipts() if db_exists else []
    tasks = [r for r in records if r.get("kind") == "task"]

    # Check source freshness
    stale = 0
    secret_notes: list[str] = []
    strict_issues: list[dict[str, str]] = []
    legacy_done = 0
    ignored_rejections: list[str] = []
    review_due: list[dict[str, Any]] = []
    today = date.today()

    for r in records:
        try:
            _, abs_p = resolve_vault_path(engine.vault_root, r["source"], must_exist=True)
            if sha256_file(abs_p) != r.get("source_hash"):
                stale += 1
        except Exception:
            stale += 1

        if r.get("has_secret"):
            secret_notes.append(r["source"])

        if r.get("validity") == "rejected" and r.get("kind") not in ("inference", "preference"):
            ignored_rejections.append(r["source"])

        if r.get("kind") == "task":
            if r.get("completion_contract") == "strict":
                if not r.get("completion_criterion"):
                    strict_issues.append({"id": r["id"], "reason": "missing_criterion"})
                if r.get("status") == "done":
                    ev = r.get("evidence_refs") or []
                    if not ev:
                        strict_issues.append({"id": r["id"], "reason": "missing_evidence"})
                    else:
                        for ref in ev:
                            try:
                                resolve_vault_path(engine.vault_root, ref, must_exist=True)
                            except Exception:
                                strict_issues.append({"id": r["id"], "reason": f"missing_evidence_file:{ref}"})
            elif r.get("status") == "done":
                legacy_done += 1

        rd = _parse_calendar_date(r.get("review_at"))
        if rd and rd <= today and not is_retired_status(r.get("status")):
            review_due.append({"source": r["source"], "review_at": rd.isoformat(), "days_overdue": (today - rd).days})

    _, supersedes_issues = engine.store.resolve_supersedes(records) if records else (set(), [])
    lint = lint_vault(engine) if db_exists else {"broken_link_count": 0, "orphan_count": 0}
    usage_flagged = NoteUsageStore(engine.state_dir).flagged_notes(engine) if db_exists else []
    pending_obs = len(ObservationLedger(engine.state_dir).list_items())

    # Check companion files & skills
    comp = read_companion_summary(engine.vault_root)
    skills_dir = engine.vault_root / ".agents" / "skills"
    installed_skills = sorted(p.name for p in skills_dir.iterdir() if p.is_dir()) if skills_dir.is_dir() else []

    if stale > 0:
        score -= min(20, stale * 2)
        warnings.append({"code": "stale_records", "message": f"{stale} indexed note(s) changed on disk; run `my-brain sync`."})
    if secret_notes:
        score -= 25
        issues.append({"code": "secrets_in_vault", "message": f"{len(secret_notes)} note(s) contain potential secrets: {secret_notes[:5]}"})
    if strict_issues:
        score -= 15
        issues.append({"code": "strict_task_issues", "message": f"{len(strict_issues)} strict task contract violation(s)."})
    if ignored_rejections:
        score -= 10
        warnings.append({"code": "ignored_rejections", "message": f"{len(ignored_rejections)} non-inference note(s) set validity: rejected."})
    if lint["broken_link_count"] > 0:
        score -= min(15, lint["broken_link_count"] * 2)
        warnings.append({"code": "broken_wikilinks", "message": f"{lint['broken_link_count']} broken wikilink(s) found."})
    if not comp["files"]:
        score -= 5
        warnings.append({"code": "no_companion", "message": "Companion files (Core.md, Rules.md, etc.) not bootstrapped yet."})

    score = max(0, min(100, score))
    if issues:
        status = "degraded" if score < 60 else "needs_attention"
    elif warnings:
        status = "needs_attention"
    else:
        status = "healthy"

    db_bytes = engine.store.db_path.stat().st_size if db_exists else 0
    return {
        "version": __version__,
        "status": status,
        "score": score,
        "vault": str(engine.vault_root),
        "state": str(engine.state_dir),
        "db_bytes": db_bytes,
        "last_sync_at": engine.store.get_metadata("last_sync_at") if db_exists else None,
        "counts": {
            "records": len(records),
            "tasks": len(tasks),
            "active_tasks": sum(1 for t in tasks if t.get("status") in ("active", "in_progress", "waiting")),
            "receipts": len(receipts),
            "stale": stale,
            "pending_observations": pending_obs,
            "flagged_feedback_notes": len(usage_flagged),
        },
        "supersedes_issues": supersedes_issues[:20],
        "task_completion": {"strict_issues": strict_issues[:20], "legacy_done": legacy_done},
        "validity": {"ignored_rejections": ignored_rejections[:20]},
        "review": {"due": review_due[:20], "due_count": len(review_due)},
        "lint": {"broken_links": lint["broken_link_count"], "orphans": lint["orphan_count"]},
        "companion": {"files": sorted(comp["files"].keys()), "unreadable": comp["unreadable_sources"]},
        "skills": installed_skills,
        "issues": issues,
        "warnings": warnings,
    }


def selftest(
    engine: SyncEngine,
    *,
    questions_file: Path | None = None,
    limit: int = 3,
    budget_chars: int = 8000,
) -> dict[str, Any]:
    """Read-only retrieval self-test against custom Q&A fixtures or auto-sampled vault notes."""
    cases: list[dict[str, Any]] = []
    if questions_file is not None:
        raw = questions_file.read_bytes().decode("utf-8-sig")
        loaded = json.loads(raw)
        if isinstance(loaded, list):
            cases = loaded
    else:
        eligible, _ = engine.store.eligible_records(audience="internal", verify_freshness=True)
        for rec in eligible[:10]:
            title = str(rec.get("title") or "").strip()
            if len(title) >= 4:
                cases.append({"query": title, "source": rec["source"]})

    passed = 0
    truncated = 0
    failed = 0
    details: list[dict[str, Any]] = []

    for case in cases:
        q = str(case.get("query") or "")
        expected = list(case.get("sources") or ([case["source"]] if case.get("source") else []))
        sentence = case.get("sentence")
        res = engine.store.retrieve(q, limit=limit, budget_chars=budget_chars, use_glossary=True)
        returned_sources = [r["source"] for r in res["records"]]
        hit_rec = next((r for r in res["records"] if r["source"] in expected), None)

        if hit_rec is None:
            outcome = "failed"
            failed += 1
        elif sentence and sentence not in hit_rec.get("text", ""):
            outcome = "truncated"
            truncated += 1
        else:
            outcome = "passed"
            passed += 1

        details.append({"query": q, "expected": expected, "returned": returned_sources, "outcome": outcome})

    return {
        "total": len(cases),
        "passed": passed,
        "truncated": truncated,
        "failed": failed,
        "pass_rate": round(passed / len(cases), 4) if cases else 1.0,
        "details": details,
    }
