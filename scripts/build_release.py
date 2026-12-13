#!/usr/bin/env python3
"""Build a verifiable release ZIP and SHA-256 checksum for My Brain."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INCLUDE = ("my_brain", "scripts/install.py", "pyproject.toml", "VERSION", "LICENSE", "README.md", "brain.md")


def build_release(dist_dir: Path | None = None) -> tuple[Path, Path]:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    out_dir = (dist_dir or (ROOT / "dist")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"my-brain-{version}.zip"
    sha_path = out_dir / f"my-brain-{version}.zip.sha256"

    files_manifest: list[str] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in INCLUDE:
            src = ROOT / item
            if src.is_file():
                zf.write(src, arcname=item)
                files_manifest.append(item)
            elif src.is_dir():
                for dp, dns, fns in os.walk(src):
                    dns[:] = sorted(d for d in dns if d != "__pycache__")
                    for fn in sorted(fns):
                        if fn.endswith((".pyc", ".pyo")):
                            continue
                        full = Path(dp) / fn
                        rel = full.relative_to(ROOT).as_posix()
                        zf.write(full, arcname=rel)
                        files_manifest.append(rel)
        zf.writestr("manifest.json", json.dumps({"name": "my-brain", "version": version, "files": sorted(files_manifest)}, indent=2))

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    print(json.dumps({"version": version, "zip": str(zip_path), "sha256": digest, "sha_file": str(sha_path)}, indent=2))
    return zip_path, sha_path


if __name__ == "__main__":
    build_release()
