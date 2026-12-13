"""Global Bridge / Gate: connect external code repositories to a central My Brain vault.

Inspired by avenoxbeyin's Global Bridge & `kapi`, lets you keep one central
Obsidian/Markdown Brain vault and attach any number of project repositories to it
with one command. Each attached repo receives a lightweight `.my-brain-link.json`
(and optional managed AGENTS.md section) pointing at the central vault and its
default project scope.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_brain.locking import atomic_write_text, ensure_private_dir
from my_brain.store import StoreError


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def global_registry_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "my-brain"
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local) / "my-brain"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        base = Path(xdg) / "my-brain"
    ensure_private_dir(base)
    return base / "bridges.json"


def _load_registry() -> dict[str, Any]:
    path = global_registry_path()
    if not path.is_file():
        return {"default_vault": None, "projects": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("projects", {})
            return data
    except (OSError, ValueError):
        pass
    return {"default_vault": None, "projects": {}}


def _save_registry(data: dict[str, Any]) -> None:
    atomic_write_text(global_registry_path(), json.dumps(data, ensure_ascii=False, indent=2) + "\n", private=True)


def set_default_vault(vault_root: Path) -> dict[str, Any]:
    reg = _load_registry()
    reg["default_vault"] = str(vault_root.resolve())
    _save_registry(reg)
    return {"status": "set", "default_vault": reg["default_vault"]}


def connect_project(
    *,
    project_dir: Path,
    vault_root: Path | None = None,
    project_name: str | None = None,
) -> dict[str, Any]:
    """Attach an external project directory to the central My Brain vault."""
    reg = _load_registry()
    resolved_vault = (
        vault_root.resolve()
        if vault_root is not None
        else (Path(reg["default_vault"]).resolve() if reg.get("default_vault") else None)
    )
    if resolved_vault is None or not resolved_vault.is_dir():
        raise StoreError("No vault specified and no default vault registered. Pass --vault /path/to/vault.")

    pdir = project_dir.resolve()
    if not pdir.is_dir():
        raise StoreError(f"Project directory does not exist: {pdir}")

    name = (project_name or pdir.name).strip()
    link_data = {
        "vault": str(resolved_vault),
        "project": name,
        "connected_at": _now_iso(),
    }
    link_file = pdir / ".my-brain-link.json"
    atomic_write_text(link_file, json.dumps(link_data, ensure_ascii=False, indent=2) + "\n")

    reg["default_vault"] = str(resolved_vault)
    reg["projects"][str(pdir)] = link_data
    _save_registry(reg)
    return {"status": "connected", "project_dir": str(pdir), "link_file": str(link_file), **link_data}


def disconnect_project(project_dir: Path) -> dict[str, Any]:
    pdir = project_dir.resolve()
    link_file = pdir / ".my-brain-link.json"
    removed_file = False
    if link_file.is_file() and not link_file.is_symlink():
        link_file.unlink()
        removed_file = True
    reg = _load_registry()
    removed_entry = reg["projects"].pop(str(pdir), None) is not None
    _save_registry(reg)
    return {"status": "disconnected", "project_dir": str(pdir), "removed_file": removed_file, "removed_entry": removed_entry}


def resolve_vault_from_cwd(cwd: Path) -> tuple[Path | None, str | None]:
    """Walk up from `cwd` looking for a My Brain vault or `.my-brain-link.json` bridge."""
    cur = cwd.resolve()
    for parent in (cur, *cur.parents):
        if (parent / ".my-brain-version").is_file() or (parent / ".my-brain-runtime.json").is_file():
            return parent, None
        link = parent / ".my-brain-link.json"
        if link.is_file() and not link.is_symlink():
            try:
                data = json.loads(link.read_text(encoding="utf-8"))
                vault = Path(data["vault"]).expanduser().resolve()
                if vault.is_dir():
                    return vault, data.get("project")
            except (OSError, ValueError, KeyError):
                pass
    reg = _load_registry()
    if reg.get("default_vault"):
        v = Path(reg["default_vault"])
        if v.is_dir():
            return v, None
    return None, None


def list_bridges() -> dict[str, Any]:
    return _load_registry()
