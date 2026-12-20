"""Real MCP sessions retain per-request identity without leaking contents."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import unittest

import httpx2
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client

from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.security_audit import AUDIT_REL
from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.vault import Vault
from tests.native_mcp_test_support import run_uvicorn

TOKEN = 't' * 32


@asynccontextmanager
async def named_client(url, name, agent):
    async with httpx2.AsyncClient(headers={'Authorization': f'Bearer {TOKEN}',
                                          'User-Agent': agent}, timeout=10) as http:
        async with Client(streamable_http_client(url, http_client=http), mode='legacy',
                          client_info=types.Implementation(name=name, version='9.1')) as client:
            yield client


class NativeSecurityAuditTests(unittest.IsolatedAsyncioTestCase):
    def settings(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'wiki').mkdir()
        (root / 'wiki/index.md').write_text('# Memory\nDurable notes.\n')
        return NativeServerSettings.from_env({'SECOND_BRAIN_ROOT': str(root),
                                             'SECOND_BRAIN_MCP_HTTP_TOKEN': TOKEN})

    async def test_persistent_clients_correlate_each_tool_and_request(self):
        settings = self.settings()
        async with run_uvicorn(create_app(settings)) as running:
            url = running.base_url + '/mcp'
            async with named_client(url, 'Codex', 'audit-codex') as first:
                async with named_client(url, 'Other', 'audit-other') as second:
                    results = await asyncio.gather(
                        first.call_tool('search_wiki', {'query':'PRIVATE QUERY'}),
                        second.call_tool('search_wiki', {'query':'PRIVATE QUERY'}))
                    results.append(await first.call_tool('recall_context', {'query':'durable'}))
            async with httpx2.AsyncClient() as http:
                response = await http.post(url, headers={'Authorization':'Bearer BAD-SECRET'},
                                           json={'private':'BODY-SECRET'})
            self.assertEqual(response.status_code, 401)
            self.assertTrue(all(not r.is_error for r in results))
        text = (settings.root / AUDIT_REL).read_text()
        rows = [json.loads(line) for line in text.splitlines()]
        calls = [r for r in rows if r['event']=='tool_call']
        self.assertEqual([r['client_name'] for r in calls].count('Codex'), 2)
        self.assertEqual([r['client_name'] for r in calls].count('Other'), 1)
        self.assertEqual(len({r['request_id'] for r in calls}), 3)
        self.assertEqual(len({r['tool_call_id'] for r in calls}), 3)
        for call in calls:
            self.assertEqual(call['authenticated_client_id'], 'second-brain-personal')
            self.assertEqual(call['peer_ip'], '127.0.0.1')
            self.assertEqual(call['client_identity_source'], 'self_reported')
            http = next(r for r in rows if r['event']=='http_request' and r['request_id']==call['request_id'])
            self.assertEqual(http['client_name'], call['client_name'])
            self.assertEqual(http['session_sha256'], call['session_sha256'])
            self.assertEqual(call['user_agent'], 'audit-codex' if call['client_name']=='Codex' else 'audit-other')
        session_requests = [r for r in rows if r['event']=='http_request'
                            and r.get('method') in {'GET', 'DELETE'} and r.get('status') == 200]
        self.assertTrue(session_requests)
        for event in session_requests:
            self.assertEqual(event['auth_state'], 'authenticated')
            self.assertEqual(event['authenticated_client_id'], 'second-brain-personal')
        recall = next(r for r in calls if r['tool']=='recall_context')
        self.assertIn('freshness', recall['local_steps_ms'])
        unauthorized = next(r for r in rows if r.get('status')==401)
        self.assertEqual(unauthorized['auth_state'], 'not_authenticated')
        self.assertEqual(unauthorized['error_code'], 'unauthorized')
        self.assertIn('request_id', unauthorized)
        self.assertTrue(any(r['event']=='runtime_start' and r['inventory']['dependencies'] for r in rows))
        metrics = (settings.root / METRICS_LOG_REL).read_text()
        self.assertNotIn('audit-codex', metrics)
        self.assertNotIn('peer_ip', metrics)
        for secret in (TOKEN, 'BAD-SECRET', 'BODY-SECRET', 'PRIVATE QUERY'):
            self.assertNotIn(secret, text)

    async def test_validation_and_handler_failures_have_safe_diagnostics(self):
        class BrokenVault(Vault):
            def search_wiki(self, *args, **kwargs):
                raise OSError('PRIVATE EXCEPTION SECRET')
        settings = self.settings()
        async with run_uvicorn(create_app(settings, BrokenVault(settings.root))) as running:
            async with named_client(running.base_url + '/mcp', 'Codex', 'audit-test') as client:
                invalid = await client.call_tool('search_wiki', {'query': 42})
                failed = await client.call_tool('search_wiki', {'query': 'ordinary'})
                self.assertTrue(invalid.is_error)
                self.assertTrue(failed.is_error)
        rows = [json.loads(line) for line in (settings.root / AUDIT_REL).read_text().splitlines()]
        calls = [r for r in rows if r['event']=='tool_call']
        self.assertEqual(calls[0]['error_code'], 'invalid_arguments')
        self.assertEqual(calls[0]['failure_stage'], 'input_validation')
        self.assertEqual(calls[1]['error_code'], 'execution_error')
        self.assertEqual(calls[1]['error_type'], 'OSError')
        self.assertEqual(calls[1]['failure_stage'], 'handler')
        self.assertEqual(len(calls[1]['error_fingerprint']), 64)
        metrics = (settings.root / METRICS_LOG_REL).read_text()
        self.assertIn('invalid_arguments', metrics)
        self.assertNotIn('PRIVATE EXCEPTION SECRET', metrics + json.dumps(rows))
