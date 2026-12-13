# My Brain — One-Paste AI Agent Installer Recipe

This file is the canonical installation guide for any AI coding agent (Claude Code, Codex CLI, Google Antigravity, Cursor, Windsurf, Kiro, OpenCode, Gemini CLI, etc.) when the user pastes:

> Read `https://raw.githubusercontent.com/thatsokdude/my-brain/main/brain.md`.
> Install **My Brain** into this folder (preserving any existing notes).
> Configure my preferred language and AI clients, run a full checkup, and verify by saving a sample decision note and recalling it.

## Non-Negotiable Rules

1. Target folder is the user's current vault/workspace directory.
2. **Never delete, move, rename, or overwrite existing user notes.**
3. Never dump private notes, credentials, API keys, or secrets into chat or logs.
4. Always run a dry-run `--plan` first when upgrading an existing vault, and verify with `doctor --human` before claiming success.
5. Keep local SQLite state **outside** the vault (the installer handles this automatically).

## Step 1 — Verify Python 3.11+

- macOS / Linux: `python3 --version`
- Windows: `py -3 --version`
- No pip packages, API keys, cloud accounts, or background daemons are required!

## Step 2 — Install My Brain

### Option A: Install via pip / pipx / uv (recommended)
```bash
pip install git+https://github.com/thatsokdude/my-brain.git
my-brain --vault "/absolute/path/to/vault" --lang en install --human
```

### Option B: Zero-pip install (clone or release ZIP)
```bash
git clone --depth=1 https://github.com/thatsokdude/my-brain.git /tmp/my-brain-src
python3 /tmp/my-brain-src/scripts/install.py --vault "/absolute/path/to/vault" --lang en --human
```

Replace `--lang en` with any supported language: `en`, `tr`, `fa`, `ar`, `es`, `fr`, `de`, `zh`, `ja`, `ru`.

## Step 3 — Verify Installation & Run Checkup

Run inside the vault root:
```bash
python3 brain.py doctor --human
python3 brain.py lint --human
python3 brain.py selftest --human
```

Confirm:
- `.my-brain-version` exists
- `AGENTS.md` contains the `<!-- my-brain:start -->` block
- `.agents/skills/` contains all 5 starter skills (`my-brain`, `brain-doctor`, `brain-update`, `brain-audit`, `memory-import`)
- `.mcp.json` is configured for native MCP clients
- `850-Companion/Core.md`, `Soul.md`, `Rules.md`, `Threads.md`, and `Last-Session.md` exist

## Step 4 — First 5-Minute Live Verification

1. Save a sample decision note:
   ```bash
   python3 brain.py note-create notes/sample-decision.md --kind decision --title "Sample Stack Decision" --text "We chose Python 3.11+ with zero external dependencies for portability."
   ```
2. Recall it (even in another language using `--also` or `knowledge/Glossary.md`):
   ```bash
   python3 brain.py context "Python dependencies decision" --human
   ```
3. Record a source-linked receipt:
   ```bash
   python3 brain.py receipt --event-id first-verify --summary "Verified My Brain installation and recall." --ref notes/sample-decision.md
   ```
4. Launch the Web Studio anytime:
   ```bash
   python3 brain.py web open
   ```
