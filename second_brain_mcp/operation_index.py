"""Publish a path-limited Git index update without traversing the full base tree."""
from __future__ import annotations

import os
from dataclasses import dataclass
import re
import tempfile
from pathlib import Path
import stat


MIN_INDEX_BYTES = 1024 * 1024


def _paths(root, commit):
    if not isinstance(commit, str) or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', commit):
        return None
    git_dir = root / '.git'
    cache = root / '.second-brain-cache'
    scratch_dir = cache / 'memory-operations'
    if any(directory.is_symlink() for directory in (git_dir, cache, scratch_dir)):
        return None
    index = git_dir / 'index'
    scratch = scratch_dir / ('advance-' + commit)
    return index, index.with_name('index.lock'), scratch


def discard_interrupted_index(root, commit):
    names = _paths(root, commit)
    if names is None:
        return
    _, lock, scratch = names
    # Never remove another Git process's index.lock. We reserve this exact
    # name with a hard link to our prepared inode, whose name survives a crash.
    try:
        if not lock.is_symlink() and not scratch.is_symlink() and lock.samefile(scratch):
            lock.unlink()
    except FileNotFoundError:
        pass
    scratch.unlink(missing_ok=True)


@dataclass(frozen=True)
class IndexImage:
    original: bytes
    replacement: bytes
    mode: int


def supported_index(root, index, git):
    if any(os.environ.get(k) for k in ('GIT_INDEX_FILE', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR')):
        return False
    if (not index.is_file() or index.is_symlink()
            or index.stat().st_size < MIN_INDEX_BYTES or any(index.parent.glob('sharedindex.*'))):
        return False
    # Hooks and special index layouts have native update side effects.
    config = git(root, 'config', '--get-regexp', r'^core\.(hookspath|sparsecheckout|splitindex|fsmonitor|sharedrepository|ignorecase|precomposeunicode)$',
                 check=False)
    if config.returncode != 1 or os.access(root / '.git/hooks/post-index-change', os.X_OK):
        return False
    return True


def build_index_image(root, base, paths, old, new, git):
    index = root / '.git/index'
    if not supported_index(root, index, git):
        return None
    mode = stat.S_IMODE(index.stat().st_mode)
    original = index.read_bytes()
    with tempfile.TemporaryDirectory(prefix='memory-index-') as tmp:
        scratch = Path(tmp) / 'index'
        scratch.write_bytes(original)
        if not _update_scratch(root, scratch, base, paths, old, new, git):
            return None
        return IndexImage(original, scratch.read_bytes(), mode)


def _update_scratch(root, scratch, base, paths, old, new, git):
    env = {**os.environ, 'GIT_INDEX_FILE': str(scratch)}
    # A concurrent Git configuration or hook change must never run checkout
    # hooks, start a monitor, or publish a shared index during private staging.
    private = ('-c', 'core.hooksPath=' + os.devnull, '-c', 'core.fsmonitor=false',
               '-c', 'core.splitIndex=false')
    indexed = git(root, *private, '--literal-pathspecs', 'ls-files', '-s', '-v', '-z', '--', *paths, env=env)
    staged = {}
    for row in indexed.stdout.split(b'\0'):
        if row:
            meta, name = row.split(b'\t', 1)
            flag, entry_mode, oid, stage = meta.split()
            if flag != b'H' or stage != b'0':
                return False
            staged[name] = (entry_mode, oid)
    if staged != old:
        return False
    # update-index can silently remove a staged file when adding a child.
    # Preserve directory/file conflicts and unmerged stages for read-tree.
    ancestors = {os.fsencode(parent) for path in paths for parent in Path(path).parents}
    changes = git(root, *private, 'diff', '--cached', '--raw', '-z', '--no-renames', '--no-ext-diff',
                  '--ita-visible-in-index', base, env=env).stdout.split(b'\0')
    if any(header.endswith(b' U') or name in ancestors
           for header, name in zip(changes[::2], changes[1::2])):
        return False
    git(root, *private, 'update-index', '-z', '--index-info', env=env, input_bytes=b''.join(new))
    return True



def advance_selected(root, base, commit, paths, git, *, fault_point=None, image=None):
    """Publish the selected entries only if Git's live index still matches."""
    names = _paths(root, commit)
    if names is None:
        return False
    index, lock, scratch = names
    if not supported_index(root, index, git):
        return False
    if image is None:
        delta = git(root, 'diff-tree', '-r', '--no-renames', '--raw', '--no-abbrev',
                    '--no-commit-id', '-z', base, commit).stdout.split(b'\0')
        old = {}
        new = []
        for header, path in zip(delta[::2], delta[1::2]):
            before, after, old_oid, new_oid, status = header.lstrip(b':').split()
            if status not in {b'A', b'M'} or after not in {b'100644', b'100755'}:
                return False
            if status == b'M':
                old[path] = (before, old_oid)
            new.append(after + b' ' + new_oid + b'\t' + path + b'\0')
        if set(delta[1::2]) != {os.fsencode(path) for path in paths}:
            return False
    mode = image.mode if image else stat.S_IMODE(index.stat().st_mode)
    original = image.original if image else index.read_bytes()
    try:
        with scratch.open('xb') as handle:
            handle.write(image.replacement if image else original)
    except FileExistsError:
        return False
    try:
        if image is None and not _update_scratch(root, scratch, base, paths, old, new, git):
            return False
        with scratch.open('rb') as handle:
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        descriptor = os.open(scratch.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)  # Recovery can identify our lock even after power loss.
        finally:
            os.close(descriptor)
        try:
            os.link(scratch, lock)
        except OSError:
            return False
        try:
            if fault_point:
                fault_point('after_git_index_lock')
            # The standard Git lock now excludes all other index publishers.
            # A concurrent stage before admission makes Git re-run the merge.
            if index.read_bytes() != original or stat.S_IMODE(index.stat().st_mode) != mode:
                return False
            os.replace(lock, index)
            fd = os.open(index.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            return True
        finally:
            # After rename Git can immediately create its own lock. Never unlink it.
            try:
                if not lock.is_symlink() and lock.samefile(scratch):
                    lock.unlink()
            except FileNotFoundError:
                pass
    finally:
        scratch.unlink(missing_ok=True)
