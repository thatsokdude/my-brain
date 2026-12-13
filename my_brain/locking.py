"""Cross-platform cooperative file locking, atomic writes, and preimage backups.

Implements the cooperative writer lock protocol (flock on POSIX, msvcrt on
Windows), atomic temp-file staging + fsync + replace, and private directory
permissions (0700/0600 on POSIX).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import secrets as _secrets
import sys
import threading
import time
from pathlib import Path
from typing import Iterator

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class LockTimeoutError(TimeoutError):
    """Raised when a cooperative vault or state lock cannot be acquired in time."""


_THREAD_LOCK_STATE = threading.local()


def _reentrant_counts() -> dict[str, int]:
    counts = getattr(_THREAD_LOCK_STATE, "counts", None)
    if counts is None:
        counts = {}
        _THREAD_LOCK_STATE.counts = counts
    return counts


def ensure_private_dir(path: Path) -> Path:
    """Create a directory with 0700 permissions on POSIX."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def atomic_write_bytes(path: Path, data: bytes, *, private: bool = False) -> None:
    """Atomically write bytes via same-directory temp file, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".mybrain-{_secrets.token_hex(6)}.tmp"
    tmp_path = path.parent / tmp_name
    fd = -1
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        mode = 0o600 if private else 0o644
        fd = os.open(str(tmp_path), flags, mode)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, private: bool = False) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), private=private)


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


@contextlib.contextmanager
def file_lock(lock_path: Path, timeout: float = 15.0) -> Iterator[None]:
    """Acquire an exclusive cooperative file lock with same-thread reentrancy.

    Never deletes the lock file on release so concurrent waiters share one inode.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_path.resolve())
    counts = _reentrant_counts()
    if counts.get(key, 0) > 0:
        counts[key] += 1
        try:
            yield
        finally:
            counts[key] -= 1
        return

    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.monotonic() + max(0.0, timeout)
    acquired = False
    try:
        while True:
            try:
                if sys.platform == "win32":
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(f"Could not acquire lock {lock_path} within {timeout}s")
                time.sleep(0.025)

        counts[key] = 1
        try:
            yield
        finally:
            counts[key] = 0
    finally:
        if acquired:
            try:
                if sys.platform == "win32":
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def vault_writer_lock(vault_root: Path, timeout: float = 15.0) -> contextlib.AbstractContextManager[None]:
    """Cooperative writer lock for human Markdown note writes inside a vault."""
    lock_dir = vault_root / ".my-brain-write"
    lock_dir.mkdir(parents=True, exist_ok=True)
    return file_lock(lock_dir / "writer.lock", timeout=timeout)


def save_preimage_backup(vault_root: Path, rel_path: str, old_bytes: bytes) -> Path:
    """Store an exact preimage byte backup before replacing a human note."""
    digest = sha256_bytes(old_bytes)
    backup_dir = ensure_private_dir(vault_root / ".my-brain-write" / "backups")
    safe_name = hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:16]
    target = backup_dir / f"{safe_name}-{digest[:16]}.bak"
    if not target.exists():
        atomic_write_bytes(target, old_bytes, private=True)
    return target
