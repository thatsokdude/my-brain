"""Quick Capture (Inbox) and local-first HTTP Mobile Ingest Server.

Allows one-command capture of text, URLs, snippets, or local files (including
zero-dependency `.docx` text extraction) into `000-Inbox/` with secret scanning
and automatic index sync.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets as _secrets
import shutil
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from my_brain.i18n.nlp import fold_text
from my_brain.locking import atomic_write_text, vault_writer_lock
from my_brain.markdown import render_markdown
from my_brain.secrets import has_secret, redact_url_secrets
from my_brain.store import StoreError
from my_brain.sync import SyncEngine

INBOX_CANDIDATES = ("000-Inbox", "📥 000-Inbox", "inbox")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def inbox_dir(vault_root: Path) -> Path:
    for name in INBOX_CANDIDATES:
        p = vault_root / name
        if p.is_dir() and not p.is_symlink():
            return p
    return vault_root / "000-Inbox"


def extract_docx_text(path: Path) -> str:
    """Zero-dependency `.docx` plain-text extractor using stdlib zipfile + ElementTree."""
    with zipfile.ZipFile(path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p in root.iter():
        if p.tag.endswith("}p"):
            texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
            if texts:
                paragraphs.append("".join(texts))
    return "\n\n".join(paragraphs)


def _slugify(text: str) -> str:
    folded = fold_text(text)
    slug = re.sub(r"[^a-z0-9\u0600-\u06ff\u0400-\u04ff\u4e00-\u9fff]+", "-", folded).strip("-")
    return slug[:48] or "capture"


def capture_item(
    engine: SyncEngine,
    *,
    text: str = "",
    url: str | None = None,
    title: str | None = None,
    file_path: Path | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    source_channel: str = "cli",
) -> dict[str, Any]:
    """Capture a thought, URL, or file into the vault's Inbox (`000-Inbox/`)."""
    if not text.strip() and not url and file_path is None:
        raise StoreError("Provide text, --url, or --file to capture")

    if url:
        if not url.startswith(("http://", "https://")):
            raise StoreError("Captured URL must start with http:// or https://")
        if redact_url_secrets(url):
            raise StoreError("Secret or credentials blocked in captured URL")

    extracted_file_text = ""
    attachment_rel: str | None = None
    if file_path is not None:
        src = file_path.expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Capture file not found: {src}")
        if src.suffix.lower() == ".docx":
            extracted_file_text = extract_docx_text(src)
        elif src.suffix.lower() in (".txt", ".md", ".json", ".csv", ".yaml", ".yml"):
            extracted_file_text = src.read_text(encoding="utf-8", errors="replace")[:50_000]

    combined = "\n".join(p for p in (title or "", text, extracted_file_text) if p)
    finding = has_secret(combined)
    if finding:
        raise StoreError(f"Secret blocked in captured content: {finding.kind}")

    now = _now_iso()
    day = now[:10]
    chosen_title = (title or "").strip()
    if not chosen_title:
        if file_path is not None:
            chosen_title = file_path.stem
        elif url:
            chosen_title = re.sub(r"^https?://", "", url).split("/")[0]
        else:
            chosen_title = text.strip().splitlines()[0][:64]

    slug = _slugify(chosen_title)
    short_hash = hashlib.sha256(f"{now}|{chosen_title}|{text}|{url}".encode("utf-8")).hexdigest()[:6]

    idir = inbox_dir(engine.vault_root)
    note_name = f"{day}-{slug}-{short_hash}.md"
    note_abs = idir / note_name

    with vault_writer_lock(engine.vault_root):
        idir.mkdir(parents=True, exist_ok=True)
        if file_path is not None:
            att_dir = idir / "attachments"
            att_dir.mkdir(parents=True, exist_ok=True)
            att_dest = att_dir / f"{day}-{short_hash}-{file_path.name}"
            shutil.copy2(file_path.expanduser().resolve(), att_dest)
            attachment_rel = att_dest.relative_to(engine.vault_root).as_posix()

        meta: dict[str, Any] = {
            "id": f"cap-{day.replace('-', '')}-{short_hash}",
            "kind": "capture",
            "title": chosen_title,
            "status": "inbox",
            "visibility": "internal",
            "captured_via": source_channel,
            "updated_at": now,
        }
        if project:
            meta["project"] = project
        if tags:
            meta["tags"] = tags
        if url:
            meta["url"] = url
        if attachment_rel:
            meta["attachment"] = attachment_rel

        body_parts = [f"# {chosen_title}"]
        if url:
            body_parts.append(f"Source: {url}")
        if attachment_rel:
            body_parts.append(f"Attachment: `{attachment_rel}`")
        if text.strip():
            body_parts.append(text.strip())
        if extracted_file_text.strip():
            body_parts.append("## Extracted Content\n\n" + extracted_file_text.strip())

        atomic_write_text(note_abs, render_markdown(meta, "\n\n".join(body_parts) + "\n"))

    rel = note_abs.relative_to(engine.vault_root).as_posix()
    engine.sync()
    return {"status": "captured", "id": meta["id"], "source": rel, "attachment": attachment_rel}


def run_ingest_server(
    engine: SyncEngine,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
) -> None:
    """Run a local-first HTTP POST `/capture` ingest server (bound to localhost by default)."""
    auth_token = token or _secrets.token_urlsafe(24)

    class IngestHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "vault": str(engine.vault_root)})
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != "/capture":
                self._send(404, {"error": "not_found"})
                return
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {auth_token}":
                self._send(401, {"error": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 2_000_000:
                    self._send(413, {"error": "invalid_payload_size"})
                    return
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                res = capture_item(
                    engine,
                    text=str(data.get("text") or ""),
                    url=data.get("url"),
                    title=data.get("title"),
                    tags=data.get("tags"),
                    project=data.get("project"),
                    source_channel="ingest-server",
                )
                self._send(201, res)
            except Exception as exc:
                self._send(400, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), IngestHandler)
    print(json.dumps({"status": "listening", "url": f"http://{host}:{port}/capture", "bearer_token": auth_token}))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
