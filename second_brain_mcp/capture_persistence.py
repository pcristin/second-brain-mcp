"""Content-aware save identity and recoverable canonical capture writes."""
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from .memory_commit import SaveEventContext
import re
import uuid
from .memory_operations import FileChange, apply_operation
from .memory_operation_journal import sha256
from .triage_save_events import CommitReceipt


@dataclass(frozen=True)
class CapturePersistenceContext:
    root: Path
    wikilink_for: Callable[[str, str], str]
    commit: Callable[[list[str], str], dict[str, Any]]
    save_events: SaveEventContext


def matching_page(requested, page, *, explicit_observed_at):
    def normalized(text):
        if not explicit_observed_at:
            text = re.sub(r'^observed_at:.*\n', '', text, count=1, flags=re.MULTILINE)
        return text
    wanted = normalized(page)
    # Include collision siblings so a retry of the second save is idempotent too.
    for path in sorted(requested.parent.glob(requested.stem+'*.md')):
        if path != requested and not re.fullmatch(re.escape(requested.stem)+r'-\d+\.md', path.name):
            continue
        if path.is_file() and not path.is_symlink() and normalized(path.read_text(encoding='utf-8')) == wanted:
            return path
    return None


def capture_changes(context: CapturePersistenceContext, target, page, page_type, title, now):
    from .memory_capture import PAGE_TYPES
    rel = target.relative_to(context.root).as_posix()
    changes = [FileChange(rel, None, page.encode())]
    indexes = [('wiki/index.md', '# Wiki Index\n')]
    folder = PAGE_TYPES[page_type]
    if folder:
        indexes.append((f'wiki/{folder}/index.md', f"# {folder.replace('-', ' ').title()}\n"))
    index_paths = []
    for path, default in indexes:
        absolute = context.root/path
        before = absolute.read_bytes() if absolute.exists() else None
        text = before.decode() if before is not None else default
        link = context.wikilink_for(rel, title)
        if link in text:
            continue
        if '## Recent Memories' not in text:
            text = text.rstrip()+'\n\n## Recent Memories\n'
        after = (text.rstrip()+f'\n- {link}\n').encode()
        changes.append(FileChange(path, sha256(before) if before is not None else None, after))
        index_paths.append(path)
    path = 'wiki/log.md'
    absolute = context.root/path
    before = absolute.read_bytes() if absolute.exists() else None
    updates = '\n'.join(f'- Updated: `{p}`' for p in [rel, *index_paths])
    after = (before or b'# Log\n') + f'\n## [{now}] memory | {title}\n\n{updates}\n- Notes: saved through second-brain MCP.\n'.encode()
    changes.append(FileChange(path, sha256(before) if before is not None else None, after))
    return changes


@dataclass(frozen=True)
class CaptureCandidate:
    operation_id: str
    timestamp: str
    git: Any


def prepare_capture(context, target, page, page_type, title, snapshot):
    from .memory_operation_git import GitOperationError
    from .memory_operation_validation import build_manifest, prepare_changes, PreflightConflict, validate_canonical_path
    from .memory_capture import PAGE_TYPES
    from .operation_index import MIN_INDEX_BYTES
    from .prepared_capture_git import prepare_git
    index = context.root / '.git/index'
    operation_id = 'capture-' + uuid.uuid4().hex
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    try:
        if not index.is_file() or index.stat().st_size < MIN_INDEX_BYTES:
            return None
        with snapshot():
            for path in {target.relative_to(context.root).as_posix(), 'wiki/index.md', 'wiki/log.md',
                         (Path('wiki') / PAGE_TYPES[page_type] / 'index.md').as_posix()}:
                validate_canonical_path(context.root, path, operation_kind='capture')
            if target.exists():
                return None
            changes = capture_changes(context, target, page, page_type, title, now)
            prepared = prepare_changes(context.root, changes, operation_kind='capture')
        manifest, digest, blobs = build_manifest(operation_id, 'capture', prepared, {})
        git = prepare_git(context.root, operation_id, prepared, manifest, digest, blobs)
        return CaptureCandidate(operation_id, now, git) if git else None
    except (GitOperationError, OSError, ValueError, PreflightConflict):
        return None


def persist_capture(context: CapturePersistenceContext, target, page, page_type, title, *, candidate=None):
    now = candidate.timestamp if candidate else datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    changes = capture_changes(context, target, page, page_type, title, now)
    result = apply_operation(context.root, operation_id=candidate.operation_id if candidate else 'capture-'+uuid.uuid4().hex,
                             kind='capture', changes=changes, metadata={},
                             save_event_vault=context.save_events, _lock_held=True,
                             **({"_capture_plan": candidate.git} if candidate else {}))
    if result['outcome'] not in {'applied', 'already_applied'}:
        raise ValueError('capture transaction failed: '+result['conflicts'][0]['reason'])
    return CommitReceipt({'committed':True, 'rev':result['commit']}, result.get('classification'))


def duplicate_receipt(context: CapturePersistenceContext, rel):
    from .triage_save_events import git_bytes
    from .memory_operation_git import staged_paths
    if not (context.root/'.git').exists():
        return {'committed':False, 'reason':'identical content already exists; not a git repository'}
    if git_bytes(context.root, ['show', 'HEAD:'+rel]) == (context.root/rel).read_bytes():
        return {'committed':False, 'reason':'identical content already committed'}
    if rel in staged_paths(context.root):
        raise ValueError('duplicate repair conflicts with a staged page')
    # Legacy interrupted saves have no journal proving ownership of shared indexes.
    # Commit only the matching page, never unrelated index/log drafts.
    receipt = context.commit([rel], 'memory: recover interrupted save')
    if not receipt.get('committed'):
        raise ValueError('duplicate persistence could not be verified')
    return receipt
