#!/usr/bin/env python3
"""Zero-dependency test runner for My Brain (works on any Python 3.11+ without pytest)."""

from __future__ import annotations

import importlib.util
import inspect
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_all() -> int:
    tests_dir = ROOT / "tests"
    passed = 0
    failed = 0
    for test_file in sorted(tests_dir.glob("test_*.py")):
        spec = importlib.util.spec_from_file_location(test_file.stem, test_file)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for name, fn in inspect.getmembers(mod, inspect.isfunction):
            if not name.startswith("test_"):
                continue
            sig = inspect.signature(fn)
            try:
                if "tmp_path" in sig.parameters:
                    with tempfile.TemporaryDirectory(prefix="my-brain-test-") as td:
                        fn(Path(td))
                else:
                    fn()
                print(f"PASS  {test_file.name}::{name}")
                passed += 1
            except Exception:
                print(f"FAIL  {test_file.name}::{name}")
                traceback.print_exc()
                failed += 1
    print(f"\nSummary: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_all())
