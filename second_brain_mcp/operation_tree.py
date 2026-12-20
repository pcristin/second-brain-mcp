"""Build an exact-path Git tree without materializing unrelated index entries."""
import os
from pathlib import PurePosixPath


def replace_tree_paths(root, base, paths, env, git):
    """Let Git stage the selected files, then replace only their tree entries.

    The private index includes tracked entries and ancestor attributes so Git
    applies the same filters, file modes, and path handling as a full read-tree.
    All directory entries outside the selected paths come from the base commit.
    """
    # Sparse and case-insensitive checkouts may depend on index entries
    # outside the named paths. Preserve Git's full-index behavior for them.
    settings = git(root, 'config', '--get-regexp', r'^core\.(sparsecheckout|ignorecase|hookspath|fsmonitor)$',
                   check=False)
    if settings.returncode != 1 or os.access(root / '.git/hooks/post-index-change', os.X_OK):
        return None
    trees = base_directories(root, base, paths, git)
    if trees is None:
        return None
    directories = list(trees)
    selected = {PurePosixPath(path) for path in paths}
    inputs = selected | {directory / '.gitattributes' for directory in directories}
    records = []
    for path in sorted(inputs):
        metadata = trees[path.parent].get(os.fsencode(path.name))
        if metadata:
            if b' blob ' not in metadata:
                return None
            records.append(metadata + b'\t' + os.fsencode(path))
    if records:
        git(root, 'update-index', '-z', '--index-info', env=env, input_bytes=b'\0'.join(records) + b'\0')
    git(root, '--literal-pathspecs', 'add', '--force', '--', *paths, env=env)
    staged = git(root, '--literal-pathspecs', 'ls-files', '-s', '-z', '--', *paths, env=env)
    seen = set()
    for entry in staged.stdout.split(b'\0'):
        if not entry:
            continue
        metadata, name = entry.split(b'\t', 1)
        mode, oid, stage = metadata.split()
        path = PurePosixPath(os.fsdecode(name))
        if path not in selected or stage != b'0' or mode not in {b'100644', b'100755', b'120000'}:
            return None
        trees[path.parent][os.fsencode(path.name)] = mode + b' blob ' + oid
        seen.add(path)
    if seen != selected:
        return None
    for directory in reversed(directories):
        records = [meta + b'\t' + name + b'\0' for name, meta in trees[directory].items()]
        # Existing entries were read from the exact base, new object IDs were
        # written by git add/mktree. Skip thousands of redundant object checks.
        tree = git(root, 'mktree', '-z', '--missing', input_bytes=b''.join(records)).stdout.strip()
        if not directory.parts:
            return tree.decode('ascii')
        trees[directory.parent][os.fsencode(directory.name)] = b'040000 tree ' + tree


def base_directories(root, base, paths, git):
    directories = {parent for path in paths for parent in PurePosixPath(path).parents}
    directories = sorted(directories, key=lambda p: (len(p.parts), p))
    trees = {}
    for directory in directories:
        tree = base.encode()
        if directory.parts:
            existing = trees[directory.parent].get(os.fsencode(directory.name))
            if existing and not existing.startswith(b'040000 tree '):
                return None
            tree = existing.rsplit(b' ', 1)[1] if existing else None
        entries = {}
        if tree:
            for entry in git(root, 'ls-tree', '-z', tree).stdout.split(b'\0'):
                if entry:
                    metadata, name = entry.split(b'\t', 1)
                    entries[name] = metadata
        trees[directory] = entries

    return trees
