"""Private audit storage, attribution and failure isolation."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from second_brain_mcp.security_audit import (
    AUDIT_REL, append_security_event, request_fields, tool_request_fields,
)


class SecurityAuditTests(unittest.TestCase):
    def test_owner_only_rotation_and_allowlist(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch('second_brain_mcp.security_audit.MAX_LOG_BYTES', 250):
                for i in range(12):
                    append_security_event(root, 'http_request', request_id=str(i),
                                          status=200, authorization='SECRET', query='SECRET')
            logs = list((root / AUDIT_REL).parent.glob('security-audit.jsonl*'))
            self.assertLessEqual(len(logs), 6)
            self.assertGreater(len(logs), 1)
            for log in logs:
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)
                self.assertNotIn('SECRET', log.read_text())
                for line in log.read_text().splitlines():
                    self.assertEqual(json.loads(line)['audit_schema_version'], 1)

    def test_failed_logging_is_visible_but_does_not_raise(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch('second_brain_mcp.security_audit.os.open', side_effect=OSError('SECRET')):
                with self.assertLogs('second_brain_mcp.security_audit', level='WARNING') as logs:
                    append_security_event(Path(temp), 'http_request', status=200)
            self.assertNotIn('SECRET', str(logs.output))

    def test_peer_proxy_and_untrusted_header_handling(self):
        scope = {'client': ('198.51.100.1', 99), 'method': 'POST', 'http_version': '1.1',
                 'headers': [(b'x-forwarded-for', b'203.0.113.8'),
                             (b'mcp-session-id', b'SECRET'),
                             (b'authorization', b'Bearer SECRET')]}
        direct = request_fields(scope)
        self.assertEqual(direct['peer_ip'], '198.51.100.1')
        self.assertEqual(direct['client_ip'], '198.51.100.1')
        self.assertEqual(direct['client_ip_source'], 'peer')
        self.assertNotIn('SECRET', json.dumps(direct))
        scope['client'] = ('127.0.0.1', 81)
        scope['headers'][0] = (b'x-forwarded-for', b'198.51.100.6, 203.0.113.8')
        forwarded = request_fields(scope)
        self.assertEqual(forwarded['peer_ip'], '127.0.0.1')
        self.assertEqual(forwarded['client_ip'], '203.0.113.8')
        self.assertEqual(forwarded['client_ip_source'], 'trusted_proxy')
        scope['headers'][0] = (b'x-forwarded-for', b'not-an-ip')
        self.assertEqual(request_fields(scope)['client_ip'], '127.0.0.1')

    def test_duplicate_proxy_headers_follow_same_order_as_transport(self):
        scope = {'client': ('127.0.0.1', 81), 'headers': [
            (b'x-forwarded-for', b'192.0.2.1'), (b'x-forwarded-for', b'192.0.2.2')]}
        self.assertEqual(request_fields(scope)['client_ip'], '192.0.2.2')

    def test_untrusted_forwarding_prefix_cannot_hide_nginx_peer(self):
        for prefix in ('not-an-ip', ','.join(['198.51.100.6'] * 40)):
            scope = {'client': ('127.0.0.1', 81), 'headers': [
                (b'x-forwarded-for', (prefix + ', 192.0.2.10').encode())]}
            self.assertEqual(request_fields(scope)['client_ip'], '192.0.2.10')
            scope['headers'] = [(b'x-forwarded-for', b'192.0.2.10, 127.0.0.1')]
            self.assertEqual(request_fields(scope)['client_ip'], '192.0.2.10')
            scope['headers'] = [(b'x-forwarded-for', b'192.0.2.10, invalid')]
            self.assertEqual(request_fields(scope)['client_ip'], '127.0.0.1')

    def test_sdk_attribution_uses_current_request_and_reports_unknown(self):
        from starlette.requests import Request
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
        from mcp.server.auth.provider import AccessToken
        user = AuthenticatedUser(AccessToken(token='SECRET', client_id='owner-client', scopes=['mcp']))
        scope = {'type':'http', 'headers':[], 'client':('192.0.2.5',1), 'user':user,
                 'second_brain_audit': {'request_id':'current-request', 'client_ip':'192.0.2.5'}}
        ctx = SimpleNamespace(request=Request(scope), protocol_version='2025-11-25',
                              session=SimpleNamespace(client_params=SimpleNamespace(
                                  client_info=SimpleNamespace(name='Codex\nclient', version='1.2'))))
        fields = tool_request_fields(ctx)
        self.assertEqual(fields['request_id'], 'current-request')
        self.assertEqual(fields['authenticated_client_id'], 'owner-client')
        self.assertEqual(fields['client_name'], 'Codex client')
        self.assertEqual(fields['client_identity_source'], 'self_reported')
        self.assertNotIn('SECRET', json.dumps(fields))
        self.assertEqual(tool_request_fields(None)['transport'], 'unknown')

    def test_each_rotated_segment_retains_runtime_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inventory = {'dependencies': [{'name': 'mcp', 'version': '2.2.0'}]}
            append_security_event(root, 'runtime_start', inventory=inventory)
            with patch('second_brain_mcp.security_audit.MAX_LOG_BYTES', 900):
                for _ in range(20):
                    append_security_event(root, 'http_request', request_id='event', status=200)
            for log in (root / AUDIT_REL).parent.glob('security-audit.jsonl*'):
                rows = [json.loads(line) for line in log.read_text().splitlines()]
                self.assertTrue(any(r.get('inventory') == inventory for r in rows))
