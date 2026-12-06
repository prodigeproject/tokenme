"""Cross-process advisory lock on a sidecar '<sid>.lock' file (stdlib only).

Windows uses msvcrt.locking(LK_NBLCK) on byte 0; POSIX uses
fcntl.flock(LOCK_EX | LOCK_NB). Both are polled with a jittered retry until a
deadline. PermissionError / EACCES (Windows contention, or a lock file another
process is deleting) count as contention, never as "no lock needed" (TM-14).

The OS drops these locks when the holder's handle closes or the process dies,
so there is no stale-lock detection and the lock file is never deleted:
deleting a locked file would let a second process lock a fresh inode.
"""
from __future__ import annotations

import errno
import os
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
    fcntl = None
else:
    import fcntl
    msvcrt = None

DEFAULT_TIMEOUT = 3.0

_CONTENTION = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK,
               getattr(errno, "EDEADLOCK", errno.EDEADLK)}
_BINARY = getattr(os, "O_BINARY", 0)


def _is_contention(exc: OSError) -> bool:
    return isinstance(exc, (PermissionError, BlockingIOError)) or exc.errno in _CONTENTION


def _try_lock(fd: int) -> bool:
    """One non-blocking attempt. True if locked, False on contention."""
    try:
        if msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if _is_contention(exc):
            return False
        raise


def _unlock(fd: int) -> None:
    if msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    """Exclusive lock on *path* (created if missing, opened like 'a+b').

    acquire() returns False when the deadline passes; it raises only for
    errors that are not contention (e.g. the directory is not writable).
    Usable as a context manager when the caller wants a hard failure:
    `with FileLock(p):` raises TimeoutError if it cannot lock.
    """

    def __init__(self, path, timeout: float = DEFAULT_TIMEOUT):
        self.path = Path(path)
        self.timeout = timeout
        self._fd: int | None = None

    @property
    def locked(self) -> bool:
        return self._fd is not None

    def acquire(self, timeout: float | None = None) -> bool:
        if self._fd is not None:
            return True
        timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + max(0.0, timeout)
        delay = 0.002
        while True:
            fd = None
            try:
                fd = os.open(str(self.path),
                             os.O_RDWR | os.O_CREAT | os.O_APPEND | _BINARY, 0o644)
                if _try_lock(fd):
                    self._fd, fd = fd, None
                    return True
            except OSError as exc:
                # Windows: opening a file that is delete-pending -> EACCES
                if not _is_contention(exc):
                    raise
            finally:
                if fd is not None:
                    os.close(fd)
            if time.monotonic() >= deadline:
                return False
            # jitter keeps a crowd of waiters from retrying in lockstep
            import random    # lazy: only contention pays for it (P0-5)
            time.sleep(random.uniform(0.5, 1.5) * delay)
            delay = min(delay * 2, 0.05)

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlock(fd)
        except OSError:
            pass   # closing the handle releases it anyway
        finally:
            os.close(fd)

    def __enter__(self) -> "FileLock":
        if not self.acquire():
            raise TimeoutError(f"could not lock {self.path} within {self.timeout}s")
        return self

    def __exit__(self, *exc) -> None:
        self.release()
