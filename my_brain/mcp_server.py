"""Zero-dependency native MCP (Model Context Protocol) stdio server for My Brain.

Works out-of-the-box with Claude Desktop, Claude Code, Cursor, Windsurf,
Google Antigravity, OpenCode, Cline, Zed, and any MCP-compatible AI agent.
Speaks JSON-RPC 2.0 over stdin/stdout (newline-delimited per MCP 2024-11-05 /
2025-03-26 stdio transport, with Content-Length header fallback).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, BinaryIO

from my_brain import __version__
from my_brain.capture import capture_item
from my_brain.companion import companion_dir, read_companion_summary
from my_brain.hygiene import doctor, recap
from my_brain.notes import note_create, note_edit, note_read
from my_brain.observations import ObservationLedger
from my_brain.sync import SyncEngine

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "brain_search",
        "description": "Search the user's local Markdown brain vault across any language using Okapi BM25, cross-lingual glossary, typo correction, and visibility filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query in any language"},
                "also": {"type": "string", "description": "Optional alternate wording in another language"},
                "project": {"type": "string", "description": "Optional project filter"},
                "limit": {"type": "integer", "default": 5},
                "budget_chars": {"type": "integer", "default": 8000},
                "near_name": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "brain_snapshot",
        "description": "Return active/waiting tasks, recent notes, and latest work receipts for session grounding.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
            },
        },
    },
    {
        "name": "brain_note_read",
        "description": "Read a vault Markdown note and return its exact text, metadata, and SHA-256 hash required for safe editing.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string", "description": "Vault-relative path, e.g. notes/decision.md"}},
            "required": ["source"],
        },
    },
    {
        "name": "brain_note_create",
        "description": "Create a new Markdown note safely (blocks secrets, never overwrites existing files, auto-syncs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Vault-relative .md path"},
                "text": {"type": "string", "description": "Markdown body"},
                "metadata": {"type": "object", "description": "Optional frontmatter metadata (id, kind, project, tags, review_at)"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["source", "text"],
        },
    },
    {
        "name": "brain_note_edit",
        "description": "Safely edit an existing Markdown note using its expected SHA-256 from brain_note_read.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "expected_sha256": {"type": "string"},
                "content": {"type": "string", "description": "Full replacement text (or supply edits)"},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
                        "required": ["old", "new"],
                    },
                },
            },
            "required": ["source", "expected_sha256"],
        },
    },
    {
        "name": "brain_task_create",
        "description": "Create an explicit tracked task note in the vault.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "title": {"type": "string"},
                "body": {"type": "string", "default": ""},
                "project": {"type": "string"},
                "status": {"type": "string", "default": "active"},
                "completion_contract": {"type": "string", "enum": ["strict"]},
                "completion_criterion": {"type": "string"},
            },
            "required": ["id", "title"],
        },
    },
    {
        "name": "brain_task_update",
        "description": "Update an existing task's metadata with optimistic expected_revision check.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "expected_revision": {"type": "integer"},
                "changes": {"type": "object"},
            },
            "required": ["id", "expected_revision", "changes"],
        },
    },
    {
        "name": "brain_receipt",
        "description": "Record an idempotent source-linked work receipt after meaningful work.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "summary": {"type": "string"},
                "refs": {"type": "array", "items": {"type": "string"}},
                "links": {"type": "array", "items": {"type": "string"}},
                "session": {"type": "string"},
            },
            "required": ["event_id", "summary", "refs"],
        },
    },
    {
        "name": "brain_observe",
        "description": "Stage a pending user observation (tendency, reaction, or correction) in the private local ledger for user approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["tendency", "reaction", "correction"]},
                "text": {"type": "string", "description": "One-line reading (1-300 chars)"},
                "quote": {"type": "string", "description": "User's exact words (1-500 chars)"},
                "session": {"type": "string", "default": "mcp"},
            },
            "required": ["type", "text", "quote"],
        },
    },
    {
        "name": "brain_capture",
        "description": "Quickly capture a thought, URL, or snippet into the vault inbox (000-Inbox/).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "default": ""},
                "url": {"type": "string"},
                "title": {"type": "string"},
                "project": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "brain_recap",
        "description": "Get an activity recap of recent dated work receipts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "default": 7},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "brain_doctor",
        "description": "Run a comprehensive read-only health checkup of the My Brain vault and local index.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class MyBrainMCPServer:
    """Stateless-per-request JSON-RPC 2.0 MCP server backed by SyncEngine."""

    def __init__(self, engine: SyncEngine) -> None:
        self.engine = engine

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id and expect no response
        if req_id is None:
            return None

        try:
            if method == "initialize":
                return self._ok(
                    req_id,
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "serverInfo": {"name": "my-brain", "version": __version__},
                        "capabilities": {"tools": {}, "resources": {}},
                    },
                )
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOLS})
            if method == "tools/call":
                name = str(params.get("name") or "")
                args = params.get("arguments") or {}
                out = self._call_tool(name, args)
                return self._ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                        "isError": False,
                    },
                )
            if method == "resources/list":
                return self._ok(req_id, {"resources": self._list_resources()})
            if method == "resources/read":
                uri = str(params.get("uri") or "")
                return self._ok(req_id, {"contents": [self._read_resource(uri)]})
            return self._err(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            if method == "tools/call":
                return self._ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                        "isError": True,
                    },
                )
            return self._err(req_id, -32000, str(exc))

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "brain_search":
            self.engine.sync()
            return self.engine.store.retrieve(
                str(args["query"]),
                also_query=args.get("also"),
                project=args.get("project"),
                limit=int(args.get("limit", 5)),
                budget_chars=int(args.get("budget_chars", 8000)),
                near_name=bool(args.get("near_name", False)),
                use_glossary=True,
                harness="mcp",
            )
        if name == "brain_snapshot":
            self.engine.sync()
            return self.engine.store.snapshot_context(
                project=args.get("project"),
                limit=int(args.get("limit", 5)),
            )
        if name == "brain_note_read":
            return note_read(self.engine, str(args["source"]))
        if name == "brain_note_create":
            return note_create(
                self.engine,
                str(args["source"]),
                str(args["text"]),
                metadata=args.get("metadata"),
                idempotency_key=args.get("idempotency_key"),
                harness="mcp",
            )
        if name == "brain_note_edit":
            return note_edit(
                self.engine,
                str(args["source"]),
                expected_sha256=args.get("expected_sha256"),
                content=args.get("content"),
                edits=args.get("edits"),
                harness="mcp",
            )
        if name == "brain_task_create":
            return self.engine.create_task(
                task_id=str(args["id"]),
                title=str(args["title"]),
                body=str(args.get("body", "")),
                project=args.get("project"),
                status=str(args.get("status", "active")),
                completion_contract=args.get("completion_contract"),
                completion_criterion=args.get("completion_criterion"),
            )
        if name == "brain_task_update":
            return self.engine.update_task(
                str(args["id"]),
                int(args["expected_revision"]),
                dict(args["changes"]),
            )
        if name == "brain_receipt":
            return self.engine.receipt(
                event_id=str(args["event_id"]),
                summary=str(args["summary"]),
                refs=list(args["refs"]),
                links=args.get("links"),
                session=args.get("session"),
                harness="mcp",
            )
        if name == "brain_observe":
            return ObservationLedger(self.engine.state_dir).add(
                obs_type=str(args["type"]),
                text=str(args["text"]),
                quote=str(args["quote"]),
                session=str(args.get("session", "mcp")),
            )
        if name == "brain_capture":
            return capture_item(
                self.engine,
                text=str(args.get("text", "")),
                url=args.get("url"),
                title=args.get("title"),
                project=args.get("project"),
                tags=args.get("tags"),
                source_channel="mcp",
            )
        if name == "brain_recap":
            return recap(self.engine, days=int(args.get("days", 7)), limit=int(args.get("limit", 20)))
        if name == "brain_doctor":
            return doctor(self.engine)
        raise ValueError(f"Unknown MCP tool: {name}")

    def _list_resources(self) -> list[dict[str, Any]]:
        resources: list[dict[str, Any]] = []
        cdir = companion_dir(self.engine.vault_root)
        if cdir.is_dir():
            for fname in ("Core.md", "Soul.md", "Rules.md", "Threads.md", "Last-Session.md"):
                if (cdir / fname).is_file():
                    resources.append(
                        {
                            "uri": f"brain://companion/{fname}",
                            "name": f"Companion: {fname}",
                            "mimeType": "text/markdown",
                        }
                    )
        return resources

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri.startswith("brain://companion/"):
            fname = uri.removeprefix("brain://companion/")
            comp = read_companion_summary(self.engine.vault_root, max_chars_per_file=20_000)
            if fname in comp["files"]:
                return {"uri": uri, "mimeType": "text/markdown", "text": comp["files"][fname]}
            raise FileNotFoundError(f"Companion file not found: {fname}")
        if uri.startswith("brain://note/"):
            rel = uri.removeprefix("brain://note/")
            data = note_read(self.engine, rel)
            return {"uri": uri, "mimeType": "text/markdown", "text": data["text"]}
        raise ValueError(f"Unsupported resource URI: {uri}")

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def serve_stdio(self, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
        """Serve JSON-RPC 2.0 over stdio until EOF."""
        inp = stdin or sys.stdin.buffer
        out = stdout or sys.stdout.buffer
        while True:
            line = inp.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            # Support Content-Length framing if a client sends LSP-style headers
            if stripped.lower().startswith(b"content-length:"):
                length = int(stripped.split(b":", 1)[1].strip())
                while True:
                    hdr = inp.readline()
                    if not hdr or hdr.strip() == b"":
                        break
                raw_body = inp.read(length)
                framed = True
            else:
                raw_body = stripped
                framed = False

            try:
                msg = json.loads(raw_body.decode("utf-8"))
            except ValueError:
                continue
            resp = self.handle_request(msg)
            if resp is None:
                continue
            encoded = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            if framed:
                out.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
            else:
                out.write(encoded + b"\n")
            out.flush()
