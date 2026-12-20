import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


class S3ClientTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.credentials = self.root / 'credentials.json'
        self.credentials.write_text(json.dumps({'access_key_id': 'sentinel-access',
                                                'secret_access_key': 'sentinel-secret'}))
        self.credentials.chmod(0o600)

    def test_credential_file_rejects_public_modes_symlinks_unknown_fields_duplicates(self):
        from second_brain_mcp.backup_s3_client import load_credentials
        self.assertEqual(load_credentials(self.credentials)['access_key_id'], 'sentinel-access')
        self.credentials.chmod(0o644)
        with self.assertRaises(ValueError):
            load_credentials(self.credentials)
        self.credentials.chmod(0o600)
        alias = self.root / 'alias'
        alias.symlink_to(self.credentials)
        with self.assertRaises((ValueError, OSError)):
            load_credentials(alias)
        for raw in ('{}', '{"access_key_id":"a","secret_access_key":"b","token":"c"}',
                    '{"access_key_id":"a","secret_access_key":"b","access_key_id":"c"}',
                    '{"access_key_id":"","secret_access_key":"b"}'):
            self.credentials.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_credentials(self.credentials)

    def test_adapter_pins_endpoint_tls_and_explicit_credentials(self):
        from second_brain_mcp.backup_s3_client import create_s3_client
        captures = {}
        class Session:
            def __init__(self, **kwargs):
                captures['credentials'] = kwargs
            def client(self, name, **kwargs):
                captures['client'] = kwargs
                return captures
        boto = types.SimpleNamespace(session=types.SimpleNamespace(Session=Session))
        config = types.SimpleNamespace(Config=lambda **kwargs: kwargs)
        settings = patch.multiple("second_brain_mcp.backup_s3_client",
                                  ENDPOINT="https://s3.example.org", REGION="us-east-1")
        settings.start()
        self.addCleanup(settings.stop)
        with patch.dict(sys.modules, {'boto3': boto, 'botocore.config': config}):
            result = create_s3_client(self.credentials, endpoint="https://s3.example.org", region="us-east-1")
        self.assertIs(result, captures)
        self.assertEqual(captures['credentials']['aws_access_key_id'], 'sentinel-access')
        self.assertEqual(captures['credentials']['aws_secret_access_key'], 'sentinel-secret')
        self.assertEqual(captures['client']['endpoint_url'], 'https://s3.example.org')
        self.assertIs(captures['client']['verify'], True)
        self.assertEqual(captures['client']['config']['signature_version'], 's3v4')
        for endpoint in ('http://s3.example.org', 'https://user:secret@s3.example.org',
                         'https://s3.example.org/?x=1', 'https://other.example'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                create_s3_client(self.credentials, endpoint=endpoint, region="us-east-1")

    def test_cli_failure_redacts_secret_bearing_input_paths(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/upload_private_backup_s3.py'
        result = subprocess.run([sys.executable, str(script), '--source-dir', str(self.root),
                                 '--state-dir', str(self.root), '--bucket', 'example-backup-bucket',
                                 '--credentials', str(self.root / 'sentinel-secret')],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('sentinel-secret', result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn('upload_failed', result.stdout)


if __name__ == '__main__':
    unittest.main()
