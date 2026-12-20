"""Private, optimistic Git inputs for standalone captures in large vaults."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from .memory_operation_git import _git, current_head, current_branch_ref, GitOperationError
from .memory_operation_journal import canonical_json, HISTORY_REL
from .operation_index import build_index_image, IndexImage
from .operation_tree import base_directories


@dataclass(frozen=True)
class CaptureGit:
    base: str
    branch_ref: str
    root_tree: str
    blobs: dict[str, str]
    trees: dict[str, bytes]
    index: IndexImage
    manifest_hash: str
    effective_at: str
    config_digest: bytes
    validated_pages: dict[str, tuple[bytes | None, bytes]]


def _oid(kind, data):
    return hashlib.sha1(kind + b' ' + str(len(data)).encode() + b'\0' + data).hexdigest()


def _ordinary_git(root, paths):
    # A private Git index can source attributes from HEAD when an attributes
    # file is missing in the working tree. That case is checked against the base
    # below. Restrict this shortcut to plain byte staging and regular Git layout.
    index = root / '.git/index'
    from .operation_index import MIN_INDEX_BYTES
    if (not index.is_file() or index.is_symlink() or (root / '.git').is_symlink()
            or index.stat().st_size < MIN_INDEX_BYTES
            or any(os.environ.get(name) for name in (
                'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
                'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                'GIT_ATTR_SOURCE', 'GIT_REPLACE_REF_BASE'))):
        return False
    config = _git(root, 'config', '--get-regexp',
                  r'^core\.(sparsecheckout|ignorecase|hookspath|fsmonitor|autocrlf|safecrlf|checkroundtripencoding|attributesfile)$',
                  check=False)
    if config.returncode != 1 or os.access(root / '.git/hooks/post-index-change', os.X_OK):
        return False
    if _git(root, 'for-each-ref', '--count=1', '--format=%(refname)', 'refs/replace/').stdout.strip():
        return False
    attrs = _git(root, '--literal-pathspecs', 'check-attr', '--all', '-z', '--', *paths)
    return not attrs.stdout


def prepare_git(root, operation_id, prepared, manifest, manifest_hash, history):
    """Only read Git state. Return disposable data bound to actual admitted bytes."""
    prefix = HISTORY_REL / operation_id
    contents = {item['path']: item['after'] for item in prepared}
    contents.update({(prefix / name).as_posix(): data for name, data in history.items()})
    contents[(prefix / 'manifest.json').as_posix()] = canonical_json(manifest)
    if not _ordinary_git(root, contents):
        return None
    config_digest = git_config_digest(root)
    base = current_head(root)
    ref = current_branch_ref(root)
    if len(base) != 40:
        return None
    directories = base_directories(root, base, contents, _git)
    if directories is None or any(b'.gitattributes' in entries for entries in directories.values()):
        return None
    old, new, blobs = {}, [], {}
    for name, data in contents.items():
        path = PurePosixPath(name)
        parent = directories[path.parent]
        previous = parent.get(os.fsencode(path.name))
        oid = _oid(b'blob', data)
        if previous:
            mode, kind, old_oid = previous.split()
            if mode != b'100644' or kind != b'blob' or old_oid.decode() == oid:
                return None
            old[os.fsencode(name)] = (mode, old_oid)
        blobs[name] = oid
        parent[os.fsencode(path.name)] = b'100644 blob ' + oid.encode()
        new.append(b'100644 ' + oid.encode() + b'\t' + os.fsencode(name) + b'\0')
    # Git compares tree entry names as if directory names ended with '/'.
    # hash-object verifies the native encoding again when installing these trees.
    trees = {}
    for directory, entries in reversed(directories.items()):
        records = []
        for name, metadata in entries.items():
            mode, kind, oid = metadata.split()
            key = name + (b'/' if kind == b'tree' else b'')
            records.append((key, mode.lstrip(b'0') + b' ' + name + b'\0' + bytes.fromhex(oid.decode())))
        payload = b''.join(data for _, data in sorted(records))
        tree = _oid(b'tree', payload)
        trees[tree] = payload
        if directory.parts:
            directories[directory.parent][os.fsencode(directory.name)] = b'040000 tree ' + tree.encode()
    image = build_index_image(root, base, list(contents), old, new, _git)
    if image is None:
        return None
    validated = {item['path']: (item['before'], item['after']) for item in prepared}
    return CaptureGit(base, ref, tree, blobs, trees, image, manifest_hash, manifest['effective_at'], config_digest, validated)


def git_config_digest(root):
    return hashlib.sha256(_git(root, 'config', '--null', '--list').stdout).digest()


def publish_tree(root, plan, base, ref, paths):
    """Install validated objects only after canonical admission and durable intent."""
    if plan.base != base or plan.branch_ref != ref or set(plan.blobs) != set(paths) or not _ordinary_git(root, paths):
        return None
    if git_config_digest(root) != plan.config_digest:
        return None
    for path in paths:
        info = (root / path).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & stat.S_IXUSR:
            return None
    expected = [plan.blobs[path] for path in paths]
    actual = _git(root, 'hash-object', '-w', '--', *paths).stdout.decode().splitlines()
    if actual != expected:
        return None
    with tempfile.TemporaryDirectory(prefix='memory-trees-') as tmp:
        files = []
        for oid, payload in plan.trees.items():
            file = Path(tmp) / oid
            file.write_bytes(payload)
            files.append(str(file))
        actual = _git(root, 'hash-object', '-w', '-t', 'tree', '--no-filters', '--', *files)
    if actual.stdout.decode().splitlines() != list(plan.trees):
        raise GitOperationError('prepared Git tree failed object verification')
    return plan.root_tree
