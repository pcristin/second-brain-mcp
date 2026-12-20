"""Runtime identity remains useful without exposing host or credential details."""
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import tempfile
import unittest
from unittest.mock import patch


class RuntimeInventoryTests(unittest.TestCase):
    def test_inventory_describes_loaded_runtime_not_vault_or_environment(self):
        from second_brain_mcp.runtime_inventory import runtime_inventory
        from second_brain_mcp.release_identity import current_release_id
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'uv.lock').write_text('PRIVATE_VAULT_MARKER')
            with patch.dict(os.environ, {'OPENAI_API_KEY': 'PRIVATE_ENV_MARKER'}):
                result = runtime_inventory(root)
            self.assertEqual(result['python_version'], platform.python_version())
            self.assertEqual(result['pid'], os.getpid())
            self.assertEqual(result['release_id'], current_release_id(root))
            self.assertEqual(result['server'], {'name': 'second-brain-mcp', 'version': '0.9.0'})
            self.assertEqual(result['os'], {
                'system': platform.system(), 'release': platform.release(), 'machine': platform.machine()})
            self.assertIn({'name': 'mcp', 'version': metadata.version('mcp')}, result['dependencies'])
            self.assertEqual(result['dependencies'], sorted(result['dependencies'], key=lambda item: (item['name'].casefold(), item['version'])))
            for item in result['dependencies']:
                self.assertEqual(set(item), {'name', 'version'})
            source_root = Path(__file__).resolve().parents[1]
            for name in ('uv.lock', 'pyproject.toml'):
                self.assertEqual(result['manifest_sha256'][name], hashlib.sha256((source_root / name).read_bytes()).hexdigest())
            encoded = json.dumps(result)
            for forbidden in ('PRIVATE_ENV_MARKER', 'PRIVATE_VAULT_MARKER', str(root), str(source_root), 'direct_url', 'hostname'):
                self.assertNotIn(forbidden, encoded)

    def test_dependency_enumeration_failure_is_bounded_and_private(self):
        from second_brain_mcp.runtime_inventory import runtime_inventory
        with patch('second_brain_mcp.runtime_inventory.metadata.distributions', side_effect=RuntimeError('PRIVATE_ERROR /secret/path')):
            result = runtime_inventory(Path('/unused-vault'))
        self.assertEqual(result['dependencies'], [])
        self.assertIn('dependencies_unavailable', result['diagnostics'])
        self.assertNotIn('PRIVATE_ERROR', json.dumps(result))
        self.assertNotIn('/secret/path', json.dumps(result))

    def test_missing_manifests_are_omitted_and_read_errors_are_safe(self):
        from second_brain_mcp.runtime_inventory import runtime_inventory
        with tempfile.TemporaryDirectory() as temp:
            package = Path(temp) / 'second_brain_mcp'
            package.mkdir()
            with patch('second_brain_mcp.runtime_inventory.__file__', str(package / 'runtime_inventory.py')):
                result = runtime_inventory(Path('/unused-vault'))
                self.assertEqual(result['manifest_sha256'], {})
                (Path(temp) / 'uv.lock').mkdir()
                result = runtime_inventory(Path('/unused-vault'))
            self.assertIn('uv.lock_unavailable', result['diagnostics'])
            self.assertNotIn(temp, json.dumps(result))

    def test_bad_distribution_does_not_hide_other_dependencies_or_leak_metadata(self):
        from types import SimpleNamespace
        from second_brain_mcp.runtime_inventory import runtime_inventory
        distributions = [
            SimpleNamespace(metadata={'Name': 'Zulu'}, version='2.0'),
            SimpleNamespace(metadata={'Name': 'alpha', 'direct_url': 'PRIVATE_URL'}, version='1.0'),
            SimpleNamespace(metadata={'Name': 'PRIVATE_NAME /secret'}, version='1.0'),
            SimpleNamespace(metadata={'Name': 'bad-version'}, version='https://PRIVATE_URL'),
            SimpleNamespace(metadata={'Name': 'alpha'}, version='1.0'),
        ]
        with patch('second_brain_mcp.runtime_inventory.metadata.distributions', return_value=distributions):
            result = runtime_inventory(Path('/unused-vault'))
        self.assertEqual(result['dependencies'], [
            {'name': 'alpha', 'version': '1.0'}, {'name': 'Zulu', 'version': '2.0'}])
        self.assertIn('dependency_metadata_invalid', result['diagnostics'])
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_release_failure_keeps_runtime_inventory_without_exception_text(self):
        from second_brain_mcp.runtime_inventory import runtime_inventory
        with patch('second_brain_mcp.runtime_inventory.current_release_id', side_effect=OSError('PRIVATE_RELEASE_ERROR')):
            result = runtime_inventory(Path('/unused-vault'))
        self.assertEqual(result['release_id'], '')
        self.assertEqual(result['python_version'], platform.python_version())
        self.assertIn('release_id_unavailable', result['diagnostics'])
        self.assertNotIn('PRIVATE_RELEASE_ERROR', json.dumps(result))
