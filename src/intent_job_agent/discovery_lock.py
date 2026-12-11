"""Nonblocking, process-scoped lock for writes performed by discovery collectors."""

import errno
import os
from contextlib import contextmanager
from pathlib import Path

from .domain import InvariantError

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def collection_lock(db_path: Path):
    """Lock an adjacent persistent file. The kernel releases it when the process exits."""
    path = db_path.with_name(db_path.name + ".discovery.lock")
    if path.is_symlink():
        raise InvariantError("Discovery lock must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            yield False
        else:
            yield True
