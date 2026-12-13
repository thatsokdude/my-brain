"""Markdown source parsing, canonical frontmatter, passage splitting, and path safety.

Supports both canonical JSON frontmatter (also valid YAML) and clean flat YAML
frontmatter (scalars, Unicode keys, inline lists, indented block lists, inline
comments, template placeholders like `{{TODAY}}`). Rejects NUL bytes, lone
surrogates, symlink escapes, and path traversal outside the vault.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class MarkdownError(ValueError):
    """Base error for invalid Markdown sources or unsafe vault paths."""


class Utf8InputError(MarkdownError):
    """Raised when text or file bytes contain invalid UTF-8, surrogates, or NUL bytes."""


class PathEscapeError(MarkdownError):
    """Raised when a relative path escapes the vault root or crosses a symlink."""


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
_MDLINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_ISO_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")

DATE_ALIAS_KEYS = ("updated_at", "updated", "modified", "last_modified", "date_modified")

# Known non-note directories or instruction files skipped by the vault scanner
DEFAULT_SKIP_DIRS = frozenset({
    ".git", ".obsidian", ".trash", ".claude", ".codex", ".antigravity",
    ".agents", ".kiro", ".opencode", ".pi", ".omp", ".cursor", ".windsurf",
    ".my-brain", ".my-brain-write", ".beyin-note-write", "node_modules",
    "__pycache__", ".venv", "venv",
})

DEFAULT_SKIP_FILES = frozenset({
    "AGENTS.md", "CLAUDE.md", "GEMINI.md", "SKILL.md", "README.md",
    "LICENSE.md", "CONTRIBUTING.md", "CHANGELOG.md",
})


@dataclass
class ParsedMarkdown:
    metadata: dict[str, Any]
    body: str
    title: str
    headings: list[tuple[int, str]]
    wikilinks: list[str]
    mdlinks: list[str]
    warnings: list[str] = field(default_factory=list)


@dataclass
class Passage:
    heading_path: str
    text: str
    start_char: int
    end_char: int


def validate_utf8_text(text: str, *, allow_nul: bool = False) -> str:
    """Reject NUL bytes and lone UTF-16 surrogates."""
    if not allow_nul and "\x00" in text:
        raise Utf8InputError("Text contains NUL (U+0000) byte")
    try:
        text.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise Utf8InputError(f"Text contains invalid UTF-8 / lone surrogate at offset {exc.start}") from exc
    return text


def decode_strict_utf8(raw: bytes) -> str:
    """Decode strict UTF-8 (supporting optional BOM) and reject NUL or CESU-8 surrogates."""
    if b"\x00" in raw:
        nul_pos = raw.index(b"\x00")
        raise Utf8InputError(f"NUL byte at offset {nul_pos}")
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise Utf8InputError(f"Invalid UTF-8 at byte offset {exc.start}: {exc.reason}") from exc
    return validate_utf8_text(text)


def normalize_rel_path(rel_path: str) -> str:
    """Normalize a vault-relative path to POSIX separators and reject unsafe segments."""
    if not rel_path or "\x00" in rel_path:
        raise PathEscapeError("Empty or NUL path")
    posix = rel_path.replace("\\", "/").strip()
    if posix.startswith("/") or re.match(r"^[A-Za-z]:", posix):
        raise PathEscapeError(f"Absolute path not allowed: {rel_path}")
    parts: list[str] = []
    for part in posix.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise PathEscapeError(f"Path traversal not allowed: {rel_path}")
        parts.append(part)
    if not parts:
        raise PathEscapeError(f"Invalid relative path: {rel_path}")
    return "/".join(parts)


def resolve_vault_path(vault_root: Path, rel_path: str, *, must_exist: bool = False) -> tuple[str, Path]:
    """Resolve a vault-relative path safely, rejecting symlinks and escapes outside vault_root."""
    norm = normalize_rel_path(rel_path)
    root = vault_root.resolve()
    candidate = root / norm

    # Check every ancestor inside vault for symlinks
    cur = root
    for part in norm.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise PathEscapeError(f"Symlink not permitted inside vault: {norm}")

    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PathEscapeError(f"Path escapes vault root: {rel_path}") from exc

    if must_exist and not resolved.is_file():
        raise FileNotFoundError(f"Vault source does not exist: {norm}")
    return norm, resolved


def extract_updated_at(metadata: dict[str, Any]) -> str | None:
    """Return canonical ISO timestamp/date from updated_at or common Obsidian aliases."""
    for key in DATE_ALIAS_KEYS:
        val = metadata.get(key)
        if isinstance(val, str) and _ISO_DATE_PREFIX_RE.match(val.strip()):
            return val.strip()
    return None


def parse_markdown(text: str, *, fallback_title: str = "") -> ParsedMarkdown:
    """Parse Markdown frontmatter (JSON or flat YAML), headings, and links."""
    validate_utf8_text(text)
    metadata: dict[str, Any] = {}
    warnings: list[str] = []
    body = text

    if text.startswith("---\n") or text.startswith("---\r\n"):
        lines = text.splitlines(keepends=True)
        end_idx: int | None = None
        for idx in range(1, len(lines)):
            if lines[idx].strip() in ("---", "..."):
                end_idx = idx
                break
        if end_idx is not None:
            fm_raw = "".join(lines[1:end_idx]).strip()
            body = "".join(lines[end_idx + 1 :])
            if fm_raw:
                metadata, fm_warnings = _parse_frontmatter(fm_raw)
                warnings.extend(fm_warnings)

    headings: list[tuple[int, str]] = []
    for line in body.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            headings.append((len(m.group(1)), m.group(2).strip()))

    title = ""
    if isinstance(metadata.get("title"), str) and metadata["title"].strip():
        title = metadata["title"].strip()
    elif headings:
        title = headings[0][1]
    else:
        title = fallback_title

    wikilinks = [unicodedata.normalize("NFC", m.group(1).strip()) for m in _WIKILINK_RE.finditer(body)]
    mdlinks = [
        m.group(1).strip()
        for m in _MDLINK_RE.finditer(body)
        if not m.group(1).strip().startswith(("http://", "https://", "mailto:", "#"))
    ]

    return ParsedMarkdown(
        metadata=metadata,
        body=body,
        title=title,
        headings=headings,
        wikilinks=wikilinks,
        mdlinks=mdlinks,
        warnings=warnings,
    )


def _parse_frontmatter(raw: str) -> tuple[dict[str, Any], list[str]]:
    """Parse canonical JSON frontmatter or flat YAML frontmatter."""
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj, []
            return {}, ["frontmatter_not_object"]
        except ValueError as exc:
            return {}, [f"invalid_json_frontmatter: {exc}"]

    result: dict[str, Any] = {}
    warnings: list[str] = []
    lines = raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if ":" not in line:
            warnings.append(f"unsupported_yaml_line:{i + 1}")
            i += 1
            continue
        key, rest = line.split(":", 1)
        key = key.strip()
        if not key or key in result:
            warnings.append(f"duplicate_or_empty_key:{key}")
            i += 1
            continue
        val_str = rest.strip()

        # Check for block list on following indented lines
        if val_str == "":
            items: list[Any] = []
            j = i + 1
            while j < len(lines):
                sub = lines[j]
                if not sub.strip() or sub.strip().startswith("#"):
                    j += 1
                    continue
                if re.match(r"^\s+-\s+", sub):
                    item_raw = re.sub(r"^\s+-\s+", "", sub).strip()
                    items.append(_parse_yaml_scalar(item_raw))
                    j += 1
                else:
                    break
            if items:
                result[key] = items
                i = j
                continue
            result[key] = None
            i += 1
            continue

        # Block scalar indicators not supported in flat YAML
        if val_str in ("|", ">", "|-", ">-", "|+", ">+"):
            warnings.append(f"unsupported_multiline_yaml:{key}")
            i += 1
            continue

        # Inline JSON/YAML list
        if val_str.startswith("[") and val_str.endswith("]"):
            result[key] = _parse_inline_list(val_str)
            i += 1
            continue

        # Inline JSON object (for facts: {"owner": "Ada"})
        if val_str.startswith("{") and val_str.endswith("}"):
            try:
                parsed_obj = json.loads(val_str)
                if isinstance(parsed_obj, dict):
                    result[key] = parsed_obj
                    i += 1
                    continue
            except ValueError:
                pass
            warnings.append(f"unsupported_flow_mapping:{key}")
            i += 1
            continue

        result[key] = _parse_yaml_scalar(val_str)
        i += 1

    return result, warnings


def _strip_inline_comment(val: str) -> str:
    if val.startswith(('"', "'")):
        quote = val[0]
        escaped = False
        for idx in range(1, len(val)):
            ch = val[idx]
            if quote == '"' and ch == "\\" and not escaped:
                escaped = True
                continue
            if ch == quote and not escaped:
                return val[: idx + 1]
            escaped = False
        return val
    # Strip ` # comment` outside quotes
    m = re.search(r"\s+#", val)
    return val[: m.start()].rstrip() if m else val


def _parse_yaml_scalar(raw: str) -> Any:
    val = _strip_inline_comment(raw.strip())
    if not val:
        return None
    if re.fullmatch(r"\{\{[A-Za-z0-9_.-]+\}\}", val):
        return val
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        if val.startswith('"'):
            try:
                return json.loads(val)
            except ValueError:
                return val[1:-1]
        return val[1:-1].replace("''", "'")
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", val):
        try:
            return int(val)
        except ValueError:
            return val
    if re.fullmatch(r"-?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            return val
    return val


def _parse_inline_list(raw: str) -> list[Any]:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return parsed
    except ValueError:
        pass
    inner = raw[1:-1].strip()
    if not inner:
        return []
    return [_parse_yaml_scalar(part) for part in inner.split(",") if part.strip()]


def render_markdown(metadata: dict[str, Any] | None, body: str) -> str:
    """Serialize Markdown with canonical JSON frontmatter (valid YAML) and LF endings."""
    validate_utf8_text(body)
    clean_body = body.replace("\r\n", "\n").replace("\r", "\n")
    if metadata:
        fm = json.dumps(metadata, ensure_ascii=False, indent=2)
        sep = "\n" if clean_body.startswith("\n") else "\n\n" if clean_body else "\n"
        out = f"---\n{fm}\n---{sep}{clean_body}"
    else:
        out = clean_body
    if out and not out.endswith("\n"):
        out += "\n"
    return out


def split_passages(body: str, *, window_chars: int = 900, overlap_chars: int = 160, max_chars: int = 1_000_000) -> list[Passage]:
    """Split a Markdown body into heading-aware passages for strict retrieval.

    Oversized sections become overlapping windows (~900 chars) so specific facts
    inside long notes are retrieved precisely with their full heading path.
    """
    clipped = body[:max_chars]
    if not clipped.strip():
        return []

    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, str, int]] = []
    buf: list[str] = []
    sec_start = 0
    offset = 0

    for line in clipped.splitlines(keepends=True):
        m = _HEADING_RE.match(line.rstrip("\r\n"))
        if m:
            if buf:
                heading_path = " > ".join(h for _, h in stack)
                sections.append((heading_path, "".join(buf), sec_start))
                buf = []
            level = len(m.group(1))
            title = m.group(2).strip()[:160]
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            sec_start = offset
        buf.append(line)
        offset += len(line)

    if buf:
        heading_path = " > ".join(h for _, h in stack)
        sections.append((heading_path, "".join(buf), sec_start))

    passages: list[Passage] = []
    for heading_path, sec_text, base_off in sections:
        text_stripped = sec_text.strip()
        if not text_stripped:
            continue
        if len(text_stripped) <= window_chars:
            passages.append(
                Passage(
                    heading_path=heading_path,
                    text=text_stripped,
                    start_char=base_off,
                    end_char=base_off + len(sec_text),
                )
            )
            continue

        step = max(200, window_chars - overlap_chars)
        pos = 0
        while pos < len(text_stripped):
            chunk = text_stripped[pos : pos + window_chars].strip()
            if chunk:
                passages.append(
                    Passage(
                        heading_path=heading_path,
                        text=chunk,
                        start_char=base_off + pos,
                        end_char=base_off + min(len(text_stripped), pos + window_chars),
                    )
                )
            if pos + window_chars >= len(text_stripped):
                break
            pos += step

    return passages
