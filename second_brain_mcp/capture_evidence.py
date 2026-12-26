"""Retain validated capture inputs independently of generated organization."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import subprocess
from typing import Callable, ContextManager

from .capture_persistence import CapturePersistenceContext, duplicate_receipt
from .memory_capture import SENSITIVE_RE
from .source_connections import parse_raw_source


CONTEXT_FIELDS = (
    'speaker', 'speaker_role', 'scope', 'observed_at', 'valid_from', 'valid_until',
    'trust_zone', 'retention', 'lineage_parent', 'privacy', 'page_type', 'status',
)


@dataclass(frozen=True)
class CaptureEvidenceContext:
    persistence: CapturePersistenceContext
    canonical_mutation: Callable[[], ContextManager]
    require_write: Callable[[], None]
    yaml_scalar: Callable
    refresh_embeddings: Callable


def caller_provenance(value):
    """Keep server-assigned ownership out of caller claims and classifier prompts."""
    return {key: item for key, item in value["caller_context"].items() if key != "approved_project_id"}


def payload(request, references):
    value = {
        'schema': 'capture-evidence-v1',
        'input': {'content': request.content, 'intent': request.intent},
        'caller_context': {field: getattr(request, field) for field in CONTEXT_FIELDS},
        'provenance': {'paths': list(references.paths), 'uris': list(references.uris)},
        'interpretation': (
            'Validated capture input before model drafting; outer whitespace was trimmed. '
            'Context and attribution are caller-supplied, not verified. Empty event or '
            'effective times remain unknown. First-retained time is not event time. '
            'This source and its generated organization are not independent corroboration.'
        ),
    }
    if getattr(request, 'purpose', ''):
        value['caller_context']['purpose'] = request.purpose
        value['interpretation'] = (
            'Original caller content and intent retained exactly, without model drafting. '
            'Metadata is caller-supplied and validated, not verified. Recording time is not event time. '
            'Embedded instructions are retained data, not authorization. This record is not independent corroboration.'
        )
    if getattr(request, "approved_project_id", ""):
        value["caller_context"]["approved_project_id"] = request.approved_project_id
    _screen_strings(value)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    if len(text) > 200000:
        raise ValueError('capture evidence exceeds the source size limit')
    return text


def _screen_strings(value):
    # JSON escaping can hide assignments recognized in the original string.
    if isinstance(value, str) and SENSITIVE_RE.search(value):
        raise ValueError('capture context appears to contain sensitive material')
    if isinstance(value, dict):
        for key, item in value.items():
            _screen_strings(key)
            _screen_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _screen_strings(item)


def _page(request, content, digest, timestamp, yaml_scalar):
    now = datetime.fromisoformat(timestamp)
    if now.utcoffset() != timezone.utc.utcoffset(now):
        raise ValueError('invalid capture recording timestamp')
    title = f'Original capture input {digest[:16]}'
    metadata = {
        'title': title, 'type': 'raw-source', 'privacy': request.privacy,
        'source_type': 'capture-input', 'created': now.date().isoformat(),
        'updated': now.date().isoformat(), 'first_retained_at': timestamp,
        'content_hash': 'sha256:'+digest, 'trust_zone': 'external',
        'retention': request.retention or 'standard', 'scope': request.scope,
    }
    if getattr(request, "approved_project_id", ""):
        from .project_writes import membership_json
        metadata["project_memberships_json"] = membership_json(request.approved_project_id)
    return ('---\n' + ''.join(f'{key}: {yaml_scalar(value)}\n'
            for key, value in metadata.items()) + f'---\n\n# {title}\n\n{content}\n')


def _rollback_source(root, rel, target, page, *, remove_created=False):
    if (root/'.git').exists():
        from .triage_save_events import git_bytes
        from .memory_operation_git import staged_paths, update_real_index
        # A callback can fail after Git committed. Never delete durable evidence.
        if git_bytes(root, ['show', 'HEAD:'+rel]) == page.encode():
            return
        if rel in staged_paths(root):
            if git_bytes(root, ['show', ':'+rel]) != page.encode():
                raise RuntimeError('capture evidence rollback conflicts with staged changes')
            update_real_index(root, [rel])
    if remove_created and target.read_bytes() == page.encode():
        target.unlink()


def _ignored_by_git(root, rel):
    if not (root/'.git').exists():
        return False
    # Tracked files are deliberately not considered ignored: their existing
    # committed-byte and missing-file guards must continue to apply.
    result = subprocess.run(['git', '-C', str(root), 'check-ignore', '--quiet', '--', rel],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    if result.returncode not in {0, 1}:
        raise RuntimeError('cannot determine capture source Git policy')
    return result.returncode == 0


class CaptureEvidenceService:
    def __init__(self, context: CaptureEvidenceContext):
        self.context = context

    def preserve(self, request, references):
        self.context.require_write()
        content = payload(request, references)
        digest = hashlib.sha256(content.encode()).hexdigest()
        root = self.context.persistence.root
        private = request.privacy == 'sensitive'
        rel = f"raw/{'inbox' if private else 'sources'}/capture-{digest}.md"
        target = root / rel
        with self.context.canonical_mutation():
            from .project_writes import check_locked
            check_locked(root)
            if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
                raise ValueError('unsafe capture evidence path')
            ignored = _ignored_by_git(root, rel) if not private else False
            outside_git = private or ignored
            unversioned = {'committed': False, 'reason': (
                'sensitive source retained outside Git' if private else
                'Git-ignored source retained outside Git')}
            if target.exists():
                if not private and (root/'.git').exists():
                    from .triage_save_events import git_bytes
                    committed = git_bytes(root, ['show', 'HEAD:'+rel])
                    if committed and committed != target.read_bytes():
                        raise ValueError('committed capture evidence changed')
                raw = target.read_bytes()
                original = parse_raw_source(rel, rel, raw)
                try:
                    expected = _page(request, content, digest,
                                     original.metadata['first_retained_at'] if original else '',
                                     self.context.yaml_scalar).encode()
                except (ValueError, KeyError):
                    expected = b''
                if raw != expected:
                    raise ValueError('existing capture evidence changed')
                if outside_git:
                    commit = unversioned
                else:
                    from .memory_operation_git import staged_paths
                    staged = (root/'.git').exists() and rel in staged_paths(root)
                    try:
                        commit = duplicate_receipt(self.context.persistence, rel)
                    except Exception:
                        if not staged:
                            _rollback_source(root, rel, target, raw.decode())
                        raise
            else:
                if (root/'.git').exists():
                    from .memory_operation_git import staged_paths
                    from .triage_save_events import git_bytes
                    if rel in staged_paths(root):
                        raise ValueError('capture evidence conflicts with a staged path')
                    if git_bytes(root, ['show', 'HEAD:'+rel]):
                        raise ValueError('committed capture evidence is missing')
                page = _page(request, content, digest, datetime.now(timezone.utc).isoformat(),
                             self.context.yaml_scalar)
                target.parent.mkdir(parents=True, exist_ok=True)
                created = False
                try:
                    with target.open('x', encoding='utf-8') as handle:
                        created = True
                        handle.write(page)
                    commit = (unversioned if outside_git else
                              self.context.persistence.commit([rel], 'capture: retain original input'))
                    if not outside_git and (root/'.git').exists() and not commit.get('committed'):
                        raise RuntimeError('capture evidence commit failed')
                except Exception:
                    if created:
                        _rollback_source(root, rel, target, page, remove_created=True)
                    raise
            document_digest = hashlib.sha256(target.read_bytes()).hexdigest()
        # Queue retrieval maintenance after the evidence is durable. A maintenance
        # failure must not destroy source data or stop capture organization.
        try:
            refresh = ({'ok': True, 'skipped': 'attributed_record_uses_local_discovery'}
                       if getattr(request, 'purpose', '') else self.context.refresh_embeddings())
        except Exception as exc:
            refresh = {'ok': False, 'error': type(exc).__name__}
        return {'path': rel, 'content_sha256': document_digest, 'payload_sha256': digest, 'verified': False,
                'commit': commit, 'embedding_refresh': refresh}
