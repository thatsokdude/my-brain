"""Multi-client AI agent configuration renderers.

Wires one My Brain vault cleanly into 10+ AI coding agents without clobbering
existing user hooks, rules, or unrelated configuration:
- Claude Code (.claude/settings.json, CLAUDE.md)
- Codex CLI (.codex/hooks.json, AGENTS.md)
- Google Antigravity (.antigravity/hooks.json, AGENTS.md)
- Cursor (.cursor/rules/my-brain.mdc, .cursor/mcp.json)
- Windsurf (.windsurf/rules/my-brain.md)
- Kiro (.kiro/hooks/my-brain.json)
- OpenCode (.opencode/plugins/my-brain.ts)
- Gemini CLI (GEMINI.md)
- Pi / OMP (.pi/extensions/my-brain.ts, .omp/hooks/pre/my-brain.ts)
- Universal MCP (.mcp.json)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ALL_CLIENTS: tuple[str, ...] = (
    "claude",
    "codex",
    "antigravity",
    "cursor",
    "windsurf",
    "kiro",
    "opencode",
    "gemini",
    "pi",
    "mcp",
)

MANAGED_START = "<!-- my-brain:start -->"
MANAGED_END = "<!-- my-brain:end -->"


def merge_managed_block(existing: str, block_body: str) -> str:
    """Insert or replace a `<!-- my-brain:start --> ... <!-- my-brain:end -->` block preserving user content."""
    block = f"{MANAGED_START}\n{block_body.strip()}\n{MANAGED_END}"
    if MANAGED_START in existing and MANAGED_END in existing:
        pre, rest = existing.split(MANAGED_START, 1)
        _, post = rest.split(MANAGED_END, 1)
        return (pre.rstrip() + ("\n\n" if pre.strip() else "") + block + ("\n\n" + post.lstrip() if post.strip() else "\n"))
    if not existing.strip():
        return block + "\n"
    return existing.rstrip() + "\n\n" + block + "\n"


def render_agents_block(lang: str = "en") -> str:
    py = "py -3" if sys.platform == "win32" else "python3"
    return f"""## My Brain (Local-First Persistent Memory — lang: {lang})

This workspace is connected to **My Brain**, a local Markdown second brain with an external SQLite BM25 index.

- **Search memory**: `{py} brain.py context "<query>" --human` (add `--also "<2nd language query>"` for cross-lingual lookup)
- **Read a note safely**: `{py} brain.py note-read <path>` (get SHA-256 before editing)
- **Create / edit notes**: `{py} brain.py note-create` / `{py} brain.py note-edit` (blocks secrets, keeps preimage backups)
- **Track tasks**: `{py} brain.py task-create` / `{py} brain.py task-update` (supports strict evidence contracts)
- **Record work receipts**: `{py} brain.py receipt --event-id <id> --summary "<outcome>" --ref <path>`
- **End-of-session handoff**: `{py} brain.py checkpoint --summary "<summary>"`
- **Checkup**: `{py} brain.py doctor --human`
- **Companion memory**: `850-Companion/Core.md`, `Soul.md`, `Rules.md`, `Threads.md`, `Last-Session.md`
- **Skills**: `.agents/skills/` (`my-brain`, `brain-doctor`, `brain-update`, `brain-audit`, `memory-import`)

### Non-negotiable Rules
1. Never store API keys, passwords, private keys, or wallet recovery phrases in vault notes.
2. Always cite the source file path when answering from memory.
3. Never mark a task `done` without actual evidence; use `note-read` + expected SHA-256 before editing human notes.
4. Keep `visibility: private` notes out of shared/public output.
"""


def _hook_cmd(vault_root: Path, harness: str, event: str) -> str:
    py = "py -3" if sys.platform == "win32" else "python3"
    entry = (vault_root / "brain.py").resolve()
    return f'{py} "{entry}" hook --harness {harness} --event {event}'


def render_claude_settings(vault_root: Path, existing_json: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge My Brain hooks into `.claude/settings.json` while preserving existing user hooks."""
    data = dict(existing_json or {})
    hooks = dict(data.get("hooks") or {})
    for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"):
        existing_entries = [
            e for e in (hooks.get(ev) or [])
            if "my-brain" not in json.dumps(e) and "brain.py" not in json.dumps(e)
        ]
        entry: dict[str, Any] = {
            "hooks": [{"type": "command", "command": _hook_cmd(vault_root, "claude", ev), "timeout": 8}]
        }
        if ev == "PostToolUse":
            entry["matcher"] = "Edit|Write|MultiEdit|NotebookEdit"
        existing_entries.append(entry)
        hooks[ev] = existing_entries
    data["hooks"] = hooks
    return data


def render_codex_hooks(vault_root: Path, existing_json: dict[str, Any] | None = None) -> dict[str, Any]:
    data = dict(existing_json or {})
    hooks = dict(data.get("hooks") or {})
    for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"):
        existing_entries = [
            e for e in (hooks.get(ev) or [])
            if "my-brain" not in json.dumps(e) and "brain.py" not in json.dumps(e)
        ]
        entry: dict[str, Any] = {
            "hooks": [{"type": "command", "command": _hook_cmd(vault_root, "codex", ev), "timeout": 8}]
        }
        if ev == "PostToolUse":
            entry["matcher"] = "apply_patch|Write|Edit"
        existing_entries.append(entry)
        hooks[ev] = existing_entries
    data["hooks"] = hooks
    return data


def render_antigravity_hooks(vault_root: Path) -> dict[str, Any]:
    return {
        "hooks": {
            ev: [{"type": "command", "command": _hook_cmd(vault_root, "antigravity", ev), "timeout": 8}]
            for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")
        }
    }


def render_kiro_hooks(vault_root: Path) -> dict[str, Any]:
    return {
        "name": "my-brain",
        "version": "1",
        "hooks": {
            ev: {"command": _hook_cmd(vault_root, "kiro", ev)}
            for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")
        },
    }


def render_cursor_rule(lang: str = "en") -> str:
    return (
        "---\n"
        "description: My Brain persistent local Markdown memory instructions\n"
        "alwaysApply: true\n"
        "---\n\n"
        + render_agents_block(lang)
    )


def render_mcp_config(vault_root: Path, existing_json: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate standard `.mcp.json` / `.cursor/mcp.json` server entry for native MCP clients."""
    data = dict(existing_json or {})
    servers = dict(data.get("mcpServers") or {})
    py = "py" if sys.platform == "win32" else "python3"
    args = ["-3", str((vault_root / "brain.py").resolve()), "mcp"] if sys.platform == "win32" else [str((vault_root / "brain.py").resolve()), "mcp"]
    servers["my-brain"] = {
        "command": py,
        "args": args,
        "env": {"MY_BRAIN_VAULT": str(vault_root.resolve())},
    }
    data["mcpServers"] = servers
    return data


def render_opencode_plugin(vault_root: Path) -> str:
    entry = str((vault_root / "brain.py").resolve()).replace("\\", "\\\\")
    return f"""// My Brain plugin for OpenCode (auto-generated)
import {{ execFileSync }} from "node:child_process";

export default function myBrainPlugin() {{
  const runHook = (event: string, payload: unknown) => {{
    try {{
      const out = execFileSync("python3", ["{entry}", "hook", "--harness", "opencode", "--event", event], {{
        input: JSON.stringify(payload ?? {{}}),
        encoding: "utf-8",
        timeout: 6000,
      }});
      return JSON.parse(out || "{{}}");
    }} catch {{
      return {{}};
    }}
  }};
  return {{
    name: "my-brain",
    onSessionStart: (ctx: unknown) => runHook("SessionStart", ctx),
    onUserPrompt: (ctx: unknown) => runHook("UserPromptSubmit", ctx),
    onStop: (ctx: unknown) => runHook("Stop", ctx),
  }};
}}
"""


def render_pi_extension(vault_root: Path) -> str:
    entry = str((vault_root / "brain.py").resolve()).replace("\\", "\\\\")
    return f"""// My Brain extension for Pi / Oh My Pi (auto-generated)
import {{ execFileSync }} from "node:child_process";

export function invokeMyBrain(event: string, payload: unknown) {{
  try {{
    const out = execFileSync("python3", ["{entry}", "hook", "--harness", "pi", "--event", event], {{
      input: JSON.stringify(payload ?? {{}}),
      encoding: "utf-8",
      timeout: 6000,
    }});
    return JSON.parse(out || "{{}}");
  }} catch {{
    return {{}};
  }}
}}
"""
