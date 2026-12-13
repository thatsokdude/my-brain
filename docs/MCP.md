# Native MCP Server Guide (`my-brain mcp`)

**My Brain** includes a zero-dependency **Model Context Protocol (MCP)** stdio server speaking JSON-RPC 2.0. Any MCP-compatible client can directly search, read, write, track tasks, capture inbox items, and run checkups without needing shell hooks.

## Configuration

When you run `my-brain install`, a ready-to-use `.mcp.json` (and `.cursor/mcp.json`) is automatically created inside your vault:

```json
{
  "mcpServers": {
    "my-brain": {
      "command": "python3",
      "args": ["/absolute/path/to/your-vault/brain.py", "mcp"],
      "env": {
        "MY_BRAIN_VAULT": "/absolute/path/to/your-vault"
      }
    }
  }
}
```

Or if you installed `my-brain` globally via `pip`/`pipx`:

```json
{
  "mcpServers": {
    "my-brain": {
      "command": "my-brain",
      "args": ["--vault", "/absolute/path/to/your-vault", "mcp"]
    }
  }
}
```

## Exposed Tools (12)

| Tool | Purpose |
| :--- | :--- |
| `brain_search` | Multilingual Okapi BM25 search (`query`, optional `also`, `project`, `near_name`) |
| `brain_snapshot` | Current active/waiting tasks, recent notes, and latest receipts |
| `brain_note_read` | Read exact note content + SHA-256 hash |
| `brain_note_create` | Safely create a new Markdown note (secret-checked, no overwrite) |
| `brain_note_edit` | Edit an existing note with SHA-256 precondition & preimage backup |
| `brain_task_create` | Create a tracked task (supports `completion_contract: "strict"`) |
| `brain_task_update` | Update task metadata with optimistic `expected_revision` |
| `brain_receipt` | Record an idempotent source-linked work receipt |
| `brain_observe` | Stage a user tendency/reaction/correction in the local pending ledger |
| `brain_capture` | Save a thought, URL, or snippet into `000-Inbox/` |
| `brain_recap` | Retrieve recent dated work receipts |
| `brain_doctor` | Run the 0–100 health checkup |

## Exposed Resources

- `brain://companion/Core.md`
- `brain://companion/Soul.md`
- `brain://companion/Rules.md`
- `brain://companion/Threads.md`
- `brain://companion/Last-Session.md`
- `brain://note/<vault-relative-path>`
