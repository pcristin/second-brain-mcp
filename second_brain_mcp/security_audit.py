"""Owner-only, bounded operational attribution; never request or tool content."""
from __future__ import annotations

from contextvars import ContextVar
from collections import OrderedDict
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import uuid
from typing import Any

from starlette.datastructures import Headers

from .recall_diagnostics import GENERATION_PHASES, LOCAL_RECALL_STEPS, WRITE_STEPS

AUDIT_REL = '.second-brain-cache/security-audit.jsonl'
MAX_LOG_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 5
RUNTIME_ID = uuid.uuid4().hex
_INVENTORY_CHECKPOINTS: OrderedDict[str, bytes] = OrderedDict()
REQUEST_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar('audit_request', default=None)
_FIELDS = frozenset({
    'request_id', 'tool_call_id', 'session_sha256', 'peer_ip', 'peer_port',
    'client_ip', 'client_ip_source', 'client_name', 'client_version',
    'client_identity_source', 'authenticated_client_id', 'auth_state',
    'transport', 'protocol_version', 'http_version', 'user_agent',
    'method', 'status', 'ok', 'duration_ms', 'tool', 'error_code', 'error_type',
    'failure_stage', 'error_fingerprint', 'release_id', 'response_bytes',
    'request_bytes', 'queue_wait_ms',
})


def safe_label(value: Any, limit: int = 160) -> str:
    if not isinstance(value, str):
        return 'unknown'
    return ''.join(c if c.isprintable() else ' ' for c in value[:limit]) or 'unknown'


def _ip(value: Any) -> str:
    try:
        return str(ipaddress.ip_address(str(value)))
    except ValueError:
        return ''


def request_fields(scope: dict[str, Any]) -> dict[str, Any]:
    headers = Headers(scope=scope)
    peer = scope.get('client') or ('', 0)
    peer_ip = _ip(peer[0])
    fields: dict[str, Any] = {
        'request_id': uuid.uuid4().hex,
        'transport': 'http', 'peer_ip': peer_ip or 'unknown',
        'peer_port': peer[1], 'client_ip': peer_ip or 'unknown',
        'client_ip_source': 'peer', 'method': safe_label(scope.get('method'), 16),
        'http_version': safe_label(scope.get('http_version'), 16),
        'user_agent': safe_label(headers.get('user-agent'), 200),
    }
    # Only our loopback nginx is trusted; walk right-to-left, as Uvicorn does.
    forwarded = ','.join(headers.getlist('x-forwarded-for'))
    if peer_ip == '127.0.0.1' and forwarded:
        # Nginx appends the real peer. Untrusted prefixes must not hide it.
        for part in reversed(forwarded.rsplit(',', 32)[-32:]):
            candidate = _ip(part.strip())
            if not candidate:
                break
            if candidate != '127.0.0.1':
                fields.update(client_ip=candidate, client_ip_source='trusted_proxy')
                break
    session = headers.get('mcp-session-id')
    if session:
        fields['session_sha256'] = hashlib.sha256(session.encode()).hexdigest()
    return fields


def authenticated_fields(scope: dict[str, Any]) -> dict[str, Any]:
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    user = scope.get('user')
    if isinstance(user, AuthenticatedUser):
        return {'auth_state': 'authenticated',
                'authenticated_client_id': safe_label(user.access_token.client_id)}
    return {'auth_state': 'not_authenticated'}


def tool_request_fields(ctx: Any) -> dict[str, Any]:
    request = getattr(ctx, 'request', None)
    scope = getattr(request, 'scope', None)
    fields: dict[str, Any] = {'transport': 'unknown', 'client_name': 'unknown',
                              'client_version': 'unknown', 'client_identity_source': 'unavailable'}
    if isinstance(scope, dict):
        fields.update(scope.get('second_brain_audit') or request_fields(scope))
        fields.update(authenticated_fields(scope))
    fields['protocol_version'] = safe_label(getattr(ctx, 'protocol_version', None), 32)
    params = getattr(getattr(ctx, 'session', None), 'client_params', None)
    info = getattr(params, 'client_info', None)
    if info is not None:
        fields.update(client_name=safe_label(info.name), client_version=safe_label(info.version),
                      client_identity_source='self_reported')
    return fields


def append_security_event(root: Path, event: str, **values: Any) -> None:
    """Bounded local evidence; failures are visible without affecting service."""
    try:
        record = {key: (safe_label(value, 256) if isinstance(value, str) else value)
                  for key, value in values.items() if key in _FIELDS
                  and isinstance(value, (str, int, float, bool))}
        for name, allowed in (('local_steps_ms', LOCAL_RECALL_STEPS), ('write_steps_ms', WRITE_STEPS)):
            durations = values.get(name)
            if isinstance(durations, dict) and (durations or name == 'local_steps_ms'):
                record[name] = {k: round(v, 3) for k, v in durations.items()
                                if k in allowed and isinstance(v, (int, float)) and 0 <= v < 1e12}
        if values.get('capture_overlap_snapshot') is True:
            record['capture_overlap_snapshot'] = True
        changes = values.get('generation_changes')
        if isinstance(changes, list) and changes:
            record['generation_changes'] = [p for p in changes[:2] if isinstance(p, str) and p in GENERATION_PHASES]
        if event == 'runtime_start' and isinstance(values.get('inventory'), dict):
            record['inventory'] = values['inventory']
        record.update(ts=datetime.now(timezone.utc).isoformat(), event=event,
                      audit_schema_version=1, runtime_id=RUNTIME_ID)
        data = (json.dumps(record, sort_keys=True, ensure_ascii=True, allow_nan=False) + '\n').encode()
        if len(data) > 65536:
            raise ValueError('audit record too large')
        path = root / AUDIT_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.parent / '.security-audit.lock'
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
        with os.fdopen(os.open(lock_path, flags, 0o600), 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            key = str(root.resolve())
            if event == 'runtime_start' and 'inventory' in record:
                _INVENTORY_CHECKPOINTS[key] = data
                _INVENTORY_CHECKPOINTS.move_to_end(key)
                while len(_INVENTORY_CHECKPOINTS) > 32:
                    _INVENTORY_CHECKPOINTS.popitem(last=False)
            new_segment = not path.exists()
            if path.exists() and path.stat().st_size + len(data) > MAX_LOG_BYTES:
                new_segment = True
                for i in range(BACKUP_COUNT, 0, -1):
                    source = path if i == 1 else Path(f'{path}.{i - 1}')
                    if source.exists():
                        os.replace(source, Path(f'{path}.{i}'))
            fd = os.open(path, flags | os.O_APPEND, 0o600)
            with os.fdopen(fd, 'ab') as handle:
                os.fchmod(handle.fileno(), 0o600)
                if new_segment and event != 'runtime_start' and key in _INVENTORY_CHECKPOINTS:
                    handle.write(_INVENTORY_CHECKPOINTS[key])
                handle.write(data)
    except Exception:
        logging.getLogger(__name__).warning('security_audit_write_failed')
