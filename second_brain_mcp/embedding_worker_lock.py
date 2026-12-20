"""OS-owned drain lock: SIGKILL releases ownership; slow calls never expire."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path


@contextmanager
def embedding_drain_lock(database: Path):
    path = database.with_name(database.name + '.embedding-drain.lock')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            pass
        yield acquired
    finally:
        if acquired: fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
