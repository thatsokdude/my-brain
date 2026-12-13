# My Brain Architecture

## Design Philosophy

1. **Markdown is authoritative.** Every note, task, decision, companion profile, glossary, and receipt lives as standard UTF-8 Markdown inside your Obsidian-compatible vault.
2. **External local state.** SQLite (`memory.sqlite3`, `writes.sqlite3`, `note-usage.sqlite3`, `goals.sqlite3`) and session markers live outside the vault in your OS's private application-state folder (`~/.local/state/my-brain/vault-<hash>`, `~/Library/Application Support/my-brain/...`, `%LOCALAPPDATA%\my-brain\...`). Syncing your vault over Git, iCloud, Syncthing, or Dropbox never corrupts SQLite.
3. **Strict vault binding.** `metadata.vault_root` binds each SQLite index to one canonical vault path and refuses cross-vault mixing unless explicitly migrated via `--rebind-state`.
4. **Zero mandatory external dependencies.** 100% Python 3.11+ standard library (including `.docx` extraction, HTTP Web Studio, stdio MCP JSON-RPC 2.0 server, and multilingual BM25).

## Architecture Overview

```
┌──────────────────────────────────────────────────────────────────────┐
│                      AI Clients & Interfaces                         │
│  Claude Code · Codex · Antigravity · Cursor · Windsurf · Kiro · MCP  │
│        CLI (my-brain / brain.py) · Multilingual RTL Web Studio       │
└───────────────────┬───────────────────────────────┬──────────────────┘
                    │ Hooks / CLI / JSON-RPC MCP    │ HTTP (localhost)
                    ▼                               ▼
┌──────────────────────────────────────────────────────────────────────┐
│                         My Brain Engine                              │
│  i18n + Multilingual NLP  │  SyncEngine  │  Cooperative Note Writer  │
│  Secret Scanner           │  BM25 + Passages │  Doctor / Lint / MOC  │
│  Observations & Feedback  │  Quick Capture   │  Global Bridge (Gate) │
└───────────────────┬───────────────────────────────┬──────────────────┘
                    │ Authoritative Markdown        │ Derived State
                    ▼                               ▼
     ┌───────────────────────────┐   ┌────────────────────────────────┐
     │  Vault Folder (Obsidian)  │   │  External Local State (0700)   │
     │  000-Inbox/               │   │  memory.sqlite3 (records/events│
     │  300-Projects/            │   │  writes.sqlite3 (session log)  │
     │  500-Knowledge/           │   │  note-usage.sqlite3 (feedback) │
     │  850-Companion/           │   │  observations.jsonl            │
     │  knowledge/Glossary.md    │   │  snapshots/ & preferences.json │
     │  tasks/ · receipts/       │   └────────────────────────────────┘
     └───────────────────────────┘
```

## Key Safety Invariants

- **Cooperative Locking & Preimage Backups:** `note-read` returns the exact byte SHA-256. `note-edit` acquires `vault_writer_lock` (`flock` on POSIX, `msvcrt` on Windows), verifies the exact SHA-256, saves a preimage backup, atomically writes + `fsync`s, and re-syncs.
- **Secret Blocking:** High-precision regex + BIP-39 recovery-phrase detection blocks API keys (OpenAI, Anthropic, GitHub, AWS, Google, Stripe, Slack, HuggingFace, Telegram), PEM private keys, JWTs, credentialed URLs, and multilingual labeled passwords across notes, receipts, captures, goals, and observations.
- **Visibility & Trust:** `public` audience sees only `public`; `internal` sees `public` + `internal`; `private` notes never leak into shared context or Web Studio; `kind: untrusted` notes never enter retrieval context.
- **Strict Task Contracts:** Tasks with `"completion_contract": "strict"` require a `completion_criterion` set *before* closing and at least one existing vault `evidence_refs` file whose first 1 MiB references the exact task ID as a standalone token.
- **Stateless Supersedes & Rejected Inferences:** `supersedes: ["id-or-path"]` retires old notes without rewriting them; `kind: inference|preference` with `validity: rejected` leaves retrieval while remaining auditable via `history`.
