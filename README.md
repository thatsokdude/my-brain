# 🧠 My Brain

**Your open-source, local-first, multilingual AI second brain — persistent cross-session Markdown memory for every AI agent, with zero external dependencies.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(stdlib%20only)-2ea44f.svg)](pyproject.toml)
[![Languages: 10 Built-in](https://img.shields.io/badge/Languages-10%20Built--in%20%2B%20RTL-8A2BE2.svg)](#multilingual-by-design)

> 🌍 Read in other languages: **English** · [Türkçe](docs/README.tr.md) · [فارسی (Persian)](docs/README.fa.md)

Switch between **Claude Code**, **Codex**, **Google Antigravity**, **Cursor**, **Windsurf**, **Kiro**, **OpenCode**, **Gemini CLI**, **Pi/OMP**, or **any MCP client** — your notes, decisions, rules, and tasks stay in one plain-text **Obsidian-compatible Markdown folder** on your own machine.

---

## ✨ Why My Brain?

Inspired by [avenoxai/avenoxbeyin](https://github.com/avenoxai/avenoxbeyin) and Andrej Karpathy's knowledge base pattern, **My Brain** rebuilds the entire local-first AI memory architecture into a clean, modular, **native multilingual** open-source package — and adds major capabilities out of the box:

| Capability | Details |
| :--- | :--- |
| **Markdown = Single Source of Truth** | Plain UTF-8 Markdown files (Obsidian-ready). No cloud lock-in, no API keys, no background daemon, zero pip runtime dependencies. |
| **External Vault-Bound SQLite Index** | Local SQLite DB lives *outside* your vault (`~/.local/state/my-brain/...`, macOS `Application Support`, Windows `LocalAppData`) so Git/iCloud/Dropbox sync never corrupts your index. |
| **🌍 Multilingual-First (10 Languages + RTL)** | Native UI, CLI, Web Studio (with automatic RTL for Persian & Arabic!), Unicode/diacritic folding, Turkish/Persian/Arabic/English/European stemming, CJK bigram BM25 tokenization, cross-lingual `Glossary.md`, dual-wording `--also` search, and multilingual secret & correction-cue detection. |
| **🔌 Native Zero-Dependency MCP Server** | Built-in JSON-RPC 2.0 stdio server (`my-brain mcp`) exposing 12 tools + companion/note resources for Claude Desktop, Cursor, Windsurf, Antigravity, Cline, and custom AI agents. |
| **🖥️ Multilingual Web Studio + Knowledge Graph** | Localhost dashboard (`my-brain web open`) with interactive HTML5 Canvas Knowledge Graph, live language switcher, dark/light mode, Task Board, Receipts timeline, Doctor checkup, Quick Capture, and 30-minute auto-idle shutdown. |
| **🛡️ Production-Grade Safety & Integrity** | Cooperative file locks (`flock`/`msvcrt`), SHA-256 preconditions (`note-read` → `note-edit`), preimage backups, idempotency keys, session write log + `session-undo`, multilingual secret & BIP-39 seed scanner, `visibility` boundaries (`public`/`internal`/`private`), `kind: untrusted` isolation, and strict task completion contracts with evidence ID verification. |
| **🩺 Doctor Checkup (0–100 Score)** | Comprehensive checkup (`doctor`), `lint` (broken wikilinks & orphans), `moc` (Map of Content generator), `audit` (overlaps & status contradictions), `triage` (due `review_at` notes & weekly digest), `recap`, and `selftest`. |
| **⚡ Quick Capture, Mobile Ingest & Global Bridge** | Drop text, URLs, or `.docx`/`.md` files into `000-Inbox/` (`capture`), receive mobile shortcuts (`ingest-server`), and connect any external git repository to your central brain (`gate connect`). |

---

## 🚀 3-Step Installation

**Requirements:** Python 3.11+ (that's it — no pip packages, no API keys, no Mem0 account, no cloud server). Obsidian is optional.

### Option 1: One-Paste AI Agent Setup (Easiest)
Open your vault folder in Claude Code, Codex, Antigravity, Cursor, or Windsurf and paste:

```text
Read https://raw.githubusercontent.com/thatsokdude/my-brain/main/brain.md.
Install My Brain into this folder (preserving any existing notes) in English.
Run a full doctor checkup, then save a sample decision note and recall it to verify.
```

### Option 2: Install via `pip` / `pipx` / `uv`
```bash
pip install git+https://github.com/thatsokdude/my-brain.git

# Install into a new or existing Obsidian vault (choose any --lang: en, tr, fa, ar, es, fr, de, zh, ja, ru)
my-brain --vault "/path/to/MyBrain" --lang en install --human
```

### Option 3: Zero-pip Install (Clone or Release ZIP)
```bash
git clone --depth=1 https://github.com/thatsokdude/my-brain.git
python3 my-brain/scripts/install.py --vault "/path/to/MyBrain" --lang en --human
```

Preview without touching a single file using `--plan`, and undo any managed installation cleanly with `rollback` (your notes are never touched):
```bash
python3 brain.py install --plan --human
python3 brain.py rollback --human
```

---

## 🌍 Multilingual By Design

Built-in locales (`my-brain languages --human`):

| Code | Language | Native | Direction | NLP Support |
| :--- | :--- | :--- | :--- | :--- |
| `en` | English | English | LTR | Stemming, stopwords, correction cues, secret labels |
| `tr` | Turkish | Türkçe | LTR | Agglutinative suffix stemmer + `p/b`, `k/ğ` softening, `ı/İ` folding |
| `fa` | Persian | فارسی | **RTL** | `ي/ك/ة` & ZWNJ normalization, Persian suffix stemming, RTL Web Studio |
| `ar` | Arabic | العربية | **RTL** | Tashkeel stripping, `ال` prefix stripping, RTL Web Studio |
| `es` | Spanish | Español | LTR | Diacritic folding, suffix stemming, stopwords, cues |
| `fr` | French | Français | LTR | Diacritic folding, suffix stemming, stopwords, cues |
| `de` | German | Deutsch | LTR | `ß`→`ss` & umlaut folding, suffix stemming, stopwords, cues |
| `zh` | Chinese | 中文 | LTR | CJK unigram + bigram BM25 tokenization, stopwords, cues |
| `ja` | Japanese | 日本語 | LTR | CJK/Kana unigram + bigram BM25 tokenization, cues |
| `ru` | Russian | Русский | LTR | Cyrillic folding, stopwords, cues, secret labels |

### Cross-Lingual Search
Search across languages effortlessly:
```bash
# Dual-wording cross-lingual query
python3 brain.py context "authentication flow" --also "احراز هویت" --human

# Or define terms once in knowledge/Glossary.md:
# - auth = authentication = kimlik doğrulama = احراز هویت = autenticación
python3 brain.py context "auth" --human
```

Drop a custom JSON file into `<vault>/.my-brain/locales/<lang>.json` to add any additional language!

---

## 🤖 Supported AI Clients

One `install` wires your vault cleanly into:

| Client | What Gets Configured |
| :--- | :--- |
| **Claude Code** | `.claude/settings.json` hooks (preserves existing hooks), `CLAUDE.md` (`@AGENTS.md`), `.claude/skills/`, `.mcp.json` |
| **Codex CLI** | `.codex/hooks.json`, managed `AGENTS.md` block, `.agents/skills/` |
| **Google Antigravity** | `.antigravity/hooks.json`, managed `AGENTS.md` block, `.agents/skills/`, `.mcp.json` |
| **Cursor** | `.cursor/rules/my-brain.mdc`, `.cursor/mcp.json` |
| **Windsurf** | `.windsurf/rules/my-brain.md` |
| **Kiro** | `.kiro/hooks/my-brain.json`, `.kiro/skills/` |
| **OpenCode** | `.opencode/plugins/my-brain.ts`, `.agents/skills/` |
| **Gemini CLI** | Managed `GEMINI.md` block |
| **Pi / Oh My Pi** | `.pi/extensions/my-brain.ts`, `.omp/hooks/pre/my-brain.ts` |
| **Any MCP Client** | Native stdio MCP server (`my-brain mcp` / `.mcp.json`) — Claude Desktop, Cline, Zed, VS Code, custom agents |

---

## 🧭 Core Workflows & CLI Cheat Sheet

```bash
# 1. Search memory (Okapi BM25 + heading-aware --strict passages + --near-name typo matching)
python3 brain.py context "database choice" --human
python3 brain.py context "Zorbat" --near-name --human
python3 brain.py context "deployment" --strict --human

# 2. Safe human-note I/O (SHA-256 precondition + preimage backup + secret scanner)
python3 brain.py note-create notes/db-decision.md --kind decision --title "Database" --text "We chose SQLite."
python3 brain.py note-read notes/db-decision.md
python3 brain.py note-edit notes/db-decision.md --expected-sha256 <SHA> --old "SQLite." --new "SQLite WAL."

# 3. Strict tasks with evidence contracts
python3 brain.py task-create --id T-101 --title "Ship v1" --strict --criterion "All tests pass"
python3 brain.py task-update T-101 --expected-revision 1 --status done --evidence-ref notes/release-check.md

# 4. Idempotent work receipts & activity recap
python3 brain.py receipt --event-id ship-v1 --summary "Released v1.0" --ref notes/db-decision.md
python3 brain.py recap --days 7 --human
python3 brain.py receipt-forget --event-id ship-v1 --apply

# 5. Session handoff, companion archival & undo
python3 brain.py checkpoint --summary "Finished API refactor" --next "Add load tests"
python3 brain.py companion-compact --keep 5
python3 brain.py session-undo --session <SESSION_ID>

# 6. Consent-first observations & feedback
python3 brain.py observation add --type preference --text "Prefers concise diffs" --quote "Keep diffs short"
python3 brain.py observation list
python3 brain.py observation approve obs-xxxx --confirm ABC123
python3 brain.py feedback notes/db-decision.md ok

# 7. Full checkup, lint, Map of Content, audit, triage, selftest
python3 brain.py doctor --human
python3 brain.py lint --human
python3 brain.py moc
python3 brain.py audit --human
python3 brain.py triage --human
python3 brain.py selftest --human

# 8. Quick Capture, Global Bridge, Web Studio, Backup, MCP
python3 brain.py capture "Check out BM25F ranking" --url https://example.com --tag search
python3 brain.py gate connect --dir /path/to/my-code-repo --project my-app
python3 brain.py web open --lang en
python3 brain.py backup
python3 brain.py mcp
```

---

## 🧩 5 Built-in Agent Skills

Installed automatically into `.agents/skills/` (plus `.claude/skills/` and `.kiro/skills/`):

1. **`my-brain`** — Search, store decisions/notes/tasks, record source-linked receipts, and run session checkpoints.
2. **`brain-doctor`** — Diagnose index freshness, hooks, broken wikilinks, strict tasks, and secret hygiene.
3. **`brain-update`** — Plan/apply upgrades, create clean vault backups, and safely roll back managed files.
4. **`brain-audit`** — Read-only verification of outdated threads, overlapping notes, and status contradictions.
5. **`memory-import`** — Transfer what ChatGPT, Claude, or Gemini already know about you into My Brain via guided Q&A prompts.

---

## 📚 Documentation

- [Architecture & Design](docs/ARCHITECTURE.md)
- [Native MCP Server Guide](docs/MCP.md)
- [One-Paste Agent Installer (`brain.md`)](brain.md)
- [Turkish README (Türkçe)](docs/README.tr.md)
- [Persian README (فارسی)](docs/README.fa.md)
- [Contributing & Adding Languages](CONTRIBUTING.md)

---

## 🙏 Acknowledgements & License

- Inspired by the local-first architecture, safety invariants, and companion workflows of [avenoxai/avenoxbeyin](https://github.com/avenoxai/avenoxbeyin) and Andrej Karpathy's knowledge base pattern.
- Licensed under the **MIT License** — free for personal and commercial use.
