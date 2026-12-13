# Changelog

## [1.0.1] - 2026-12-13

### Fixed
- **Python 3.11 Compatibility**: Extracted NUL byte offset outside f-string in `my_brain/markdown.py`.
- **Windows Console UTF-8 Output**: Added UTF-8 stdout/stderr reconfiguration and safe fallback printing in `my_brain/cli.py` so all 10 languages (including Persian, Arabic, Turkish, Chinese, Japanese, Russian) render cleanly on Windows cp1252 terminals.
- **Cross-Second Idempotency**: Computed `note-create` idempotency request fingerprint from caller-supplied metadata before injecting the auto-generated `updated_at` timestamp, ensuring idempotent retries succeed across second boundaries.

## [1.0.0] - 2026-12-13

### Added
- **Multilingual Core (`my_brain.i18n`)**: 10 built-in languages (`en`, `tr`, `fa`, `ar`, `es`, `fr`, `de`, `zh`, `ja`, `ru`) with automatic RTL support for Persian & Arabic, custom locale pack loading, multilingual Unicode normalization, Turkish/Persian/Arabic/English/European stemming, CJK unigram+bigram BM25 tokenization, cross-lingual `Glossary.md`, dual-wording `--also`, typo `--near-name`, and multilingual correction cues.
- **Local-First Memory Engine (`store.py`, `sync.py`, `notes.py`)**: External SQLite index bound strictly to canonical vault root, Okapi BM25 + heading-aware passage retrieval, visibility (`public`/`internal`/`private`), `kind: untrusted` isolation, `supersedes` resolution, `validity: rejected`, strict task completion contracts with evidence ID verification, idempotent work receipts + deterministic daily/outcomes projections, `receipt-forget` tombstones, cooperative file locking, SHA-256 preconditions, preimage backups, idempotency journal, write log, and `session-undo`.
- **Native Zero-Dependency MCP Server (`mcp_server.py`)**: JSON-RPC 2.0 stdio server exposing 12 tools + companion/note MCP resources for Claude Desktop, Claude Code, Cursor, Windsurf, Antigravity, OpenCode, and Cline.
- **Multilingual & RTL Web Studio (`web.py`)**: Built-in localhost dashboard with live language switcher, dark/light theme, Knowledge Graph canvas, instant multilingual search, Task Board, Receipts timeline, Doctor checkup, and Quick Capture.
- **Universal Multi-Client Installer (`installer.py`, `clients.py`, `brain.md`)**: One-command wiring for 10+ AI clients with `--plan`, snapshot rollback, 5 universal starter skills, and clean ZIP backup.
- **Companion, Observations, Hygiene, Capture & Global Bridge**: Full companion bootstrap & lossless monthly archiver, consent-first observations ledger, learning queue, note feedback, 0–100 Doctor checkup, Vault Lint, MOC generator, Read-only Audit, Triage, Recap, Selftest, Quick Capture (with zero-dep `.docx` extraction), Mobile HTTP Ingest Server, and Global Bridge (`gate`).
