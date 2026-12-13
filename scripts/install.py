#!/usr/bin/env python3
"""Standalone zero-dependency installer script for My Brain.

Works directly from a downloaded release ZIP or git clone without requiring pip:
    python3 scripts/install.py --vault "/path/to/MyBrain" --lang en
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from my_brain.cli import main  # noqa: E402


if __name__ == "__main__":
    argv = sys.argv[1:]
    # Extract global options (--vault, --state, --lang, --human, --json) before `install`
    global_opts: list[str] = []
    sub_opts: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("--vault", "--state", "--lang") and i + 1 < len(argv):
            global_opts.extend([tok, argv[i + 1]])
            i += 2
        elif tok in ("--human", "--json"):
            global_opts.append(tok)
            i += 1
        else:
            sub_opts.append(tok)
            i += 1
    raise SystemExit(main([*global_opts, "install", *sub_opts]))
