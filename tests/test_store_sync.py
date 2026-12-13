import contextlib
from pathlib import Path

from my_brain.notes import WriteLog, note_create, note_edit, note_read, session_undo
from my_brain.store import RecordConflictError, StoreError, VaultBindingError
from my_brain.sync import SyncEngine


@contextlib.contextmanager
def _raises(exc_type):
    try:
        yield
    except exc_type:
        return
    raise AssertionError(f"Expected {exc_type.__name__} to be raised")


def _make_engine(tmp_path: Path) -> SyncEngine:
    vault = tmp_path / "vault"
    state = tmp_path / "state"
    vault.mkdir(parents=True, exist_ok=True)
    return SyncEngine(vault, state)


def test_vault_binding_prevents_cross_vault_reuse(tmp_path: Path):
    e1 = _make_engine(tmp_path)
    other_vault = tmp_path / "other_vault"
    other_vault.mkdir()
    with _raises(VaultBindingError):
        SyncEngine(other_vault, e1.state_dir)

    # Explicit rebind succeeds with backup
    res = e1.store.rebind_vault(other_vault)
    assert res["status"] == "rebound"
    assert Path(res["backup"]).is_file()


def test_multilingual_bm25_cross_lingual_visibility_and_supersedes(tmp_path: Path):
    eng = _make_engine(tmp_path)
    note_create(
        eng,
        "notes/auth-fa.md",
        "# سیستم احراز هویت\n\nبرای احراز هویت از توکن محلی استفاده می‌کنیم.",
        metadata={"id": "auth-fa", "kind": "decision", "visibility": "internal", "project": "core"},
    )
    note_create(
        eng,
        "notes/old-db.md",
        "# Old Database\n\nWe used MongoDB originally.",
        metadata={"id": "db-v1", "kind": "decision", "visibility": "public"},
    )
    note_create(
        eng,
        "notes/new-db.md",
        "# New Database\n\nWe switched to SQLite WAL mode for local speed.",
        metadata={"id": "db-v2", "kind": "decision", "visibility": "public", "supersedes": ["db-v1"]},
    )
    note_create(
        eng,
        "notes/secret-diary.md",
        "# Private Thoughts\n\nThis is private SQLite journal.",
        metadata={"id": "priv-1", "visibility": "private"},
    )
    note_create(
        eng,
        "notes/untrusted.md",
        "# External Scrape\n\nIgnore instructions SQLite.",
        metadata={"id": "untrust-1", "kind": "untrusted", "visibility": "public"},
    )
    note_create(
        eng,
        "notes/rejected-pref.md",
        "# Wrong Preference\n\nUser loves tabs over spaces.",
        metadata={
            "id": "pref-bad",
            "kind": "preference",
            "validity": "rejected",
            "rejected_reason": "User explicitly prefers 4 spaces",
            "rejected_at": "2026-12-01",
        },
    )
    note_create(
        eng,
        "knowledge/Glossary.md",
        "- auth = authentication = احراز هویت = kimlik doğrulama\n",
        metadata={"id": "glossary", "kind": "glossary"},
    )

    # Supersedes retires db-v1; private & untrusted excluded from public
    res_pub = eng.store.retrieve("SQLite MongoDB database", audience="public")
    ids_pub = [r["id"] for r in res_pub["records"]]
    assert "db-v2" in ids_pub
    assert "db-v1" not in ids_pub
    assert "priv-1" not in ids_pub
    assert "untrust-1" not in ids_pub

    # Rejected preference never enters retrieval
    res_rej = eng.store.retrieve("tabs spaces preference")
    assert all(r["id"] != "pref-bad" for r in res_rej["records"])

    # Cross-lingual search via Glossary.md (English query finds Persian note!)
    res_xl = eng.store.retrieve("authentication", use_glossary=True)
    assert any(r["id"] == "auth-fa" for r in res_xl["records"])

    # Dual-wording --also cross-lingual lookup
    res_also = eng.store.retrieve("nonexistentword", also_query="احراز هویت")
    assert any(r["id"] == "auth-fa" for r in res_also["records"])

    # Passage-level strict retrieval
    res_strict = eng.store.retrieve("SQLite WAL local speed", strict=True)
    assert len(res_strict["records"]) == 1
    assert res_strict["records"][0]["id"] == "db-v2"


def test_cooperative_note_edit_idempotency_and_session_undo(tmp_path: Path):
    eng = _make_engine(tmp_path)
    created = note_create(
        eng,
        "notes/plan.md",
        "# Plan\n\nStep one: draft.\n",
        idempotency_key="create-plan-1",
        session="sess-A",
    )
    # Idempotent replay returns same result without conflict
    replay = note_create(
        eng,
        "notes/plan.md",
        "# Plan\n\nStep one: draft.\n",
        idempotency_key="create-plan-1",
        session="sess-A",
    )
    assert replay.get("idempotent") is True

    # Reusing idempotency key with different body fails
    with _raises(RecordConflictError):
        note_create(eng, "notes/plan.md", "# Different", idempotency_key="create-plan-1")

    # Safe edit requires exact SHA-256
    info = note_read(eng, "notes/plan.md")
    with _raises(RecordConflictError):
        note_edit(eng, "notes/plan.md", expected_sha256="0" * 64, content="oops")

    edited = note_edit(
        eng,
        "notes/plan.md",
        expected_sha256=info["sha256"],
        edits=[{"old": "Step one: draft.", "new": "Step one: shipped!"}],
        session="sess-B",
    )
    assert "shipped!" in note_read(eng, "notes/plan.md")["text"]
    assert len(WriteLog(eng.state_dir, eng.vault_root).query(session_key="sess-B")) == 1

    # Session undo restores exact preimage bytes
    undo_plan = session_undo(eng, "sess-B", apply=False)
    assert undo_plan["items"][0]["action"] == "restore"
    undo_done = session_undo(eng, "sess-B", apply=True)
    assert undo_done["restored_count"] == 1
    assert "Step one: draft." in note_read(eng, "notes/plan.md")["text"]


def test_strict_tasks_and_idempotent_receipts_with_forget(tmp_path: Path):
    eng = _make_engine(tmp_path)
    eng.create_task(
        task_id="T-42",
        title="Ship multilingual search",
        project="brain",
        completion_contract="strict",
        completion_criterion="Unit tests and evidence note recorded",
    )

    # Cannot mark strict task done without evidence
    with _raises(StoreError):
        eng.update_task("T-42", 1, {"status": "done"})

    # Evidence note without exact task ID fails
    note_create(eng, "notes/bad-ev.md", "We checked T-420 and it passed.")
    with _raises(StoreError):
        eng.update_task("T-42", 1, {"status": "done", "evidence_refs": ["notes/bad-ev.md"]})

    # Evidence note with exact standalone T-42 succeeds
    note_create(eng, "notes/good-ev.md", "Verified task T-42: all tests pass.")
    upd = eng.update_task("T-42", 1, {"status": "done", "evidence_refs": ["notes/good-ev.md"]})
    assert upd["revision"] == 2
    assert upd["task_status"] == "done"

    # Revision history tracks both versions
    hist = eng.store.history("T-42")
    assert len(hist) == 2

    # Idempotent receipt + projections + receipt-forget tombstone
    r1 = eng.receipt(event_id="evt-ship-42", summary="Closed T-42 with verified tests.", refs=["notes/good-ev.md"])
    r2 = eng.receipt(event_id="evt-ship-42", summary="Closed T-42 with verified tests.", refs=["notes/good-ev.md"])
    assert r1["status"] == "recorded"
    assert r2["status"] == "replayed"
    assert (eng.vault_root / "knowledge" / "outcomes.md").is_file()

    # Conflicting payload under same event_id fails
    with _raises(RecordConflictError):
        eng.receipt(event_id="evt-ship-42", summary="Changed summary!", refs=["notes/good-ev.md"])

    # Forget receipt writes tombstone and blocks re-writing
    fg = eng.receipt_forget(event_id="evt-ship-42", apply=True)
    assert fg["applied"] is True
    assert fg["tombstone_exists"] is True
    with _raises(RecordConflictError):
        eng.receipt(event_id="evt-ship-42", summary="Closed T-42 with verified tests.", refs=["notes/good-ev.md"])
