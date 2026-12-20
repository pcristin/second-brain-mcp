"""Process-local wiki metadata refreshed by exact file stat versions."""
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import stat
from threading import RLock

from .frontmatter import parse_frontmatter

_LOCK = RLock()
_ROOTS = OrderedDict()


def _version(info):
    return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _wiki_directories(root):
    try:
        yield from os.fwalk(root / "wiki", follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        # An empty/new vault need not have a wiki directory yet.
        return


def wiki_metadata(root):
    root = Path(root).resolve()
    with _LOCK:
        previous = _ROOTS.get(root, {})
        records = {}
        # fwalk pins each directory and refuses symlink directories, including
        # wiki itself. Check entries relative to that fd, even on a cache hit.
        for folder, _, names, directory in _wiki_directories(root):
            prefix = os.path.relpath(folder, root) + "/"
            for name in names:
                if not name.endswith(".md"):
                    continue
                relative = prefix + name
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    version = _version(info)
                    old = previous.get(relative)
                    if old and old["version"] == version:
                        records[relative] = old
                        continue
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    with os.fdopen(fd, "rb") as handle:
                        if _version(os.fstat(fd)) != version:
                            continue
                        raw = handle.read()
                        if _version(os.fstat(fd)) != version:
                            continue
                    records[relative] = {
                        "version": version, "metadata": parse_frontmatter(raw.decode()) or {},
                        "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw),
                    }
                except (OSError, UnicodeError, ValueError):
                    continue
        # Preserve pathlib's component-wise ordering for bounded triage candidates.
        records = dict(sorted(records.items(), key=lambda item: item[0].split("/")))
        _ROOTS[root] = records
        _ROOTS.move_to_end(root)
        while len(_ROOTS) > 8:
            _ROOTS.popitem(last=False)
        return records
