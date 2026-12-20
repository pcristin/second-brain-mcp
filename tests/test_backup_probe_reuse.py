import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.backup_health import BackupHealthService


class BackupProbeTests(unittest.TestCase):
    def test_unchanged_archive_reuses_inspection_and_replacement_is_verified(self):
        with tempfile.TemporaryDirectory() as d:
            archive = Path(d) / 'backup.tar.gz'

            def write(path, value):
                data = json.dumps({'created_at': value}).encode()
                member = tarfile.TarInfo('manifest.json')
                member.size = len(data)
                with tarfile.open(path, 'w:gz') as tar:
                    tar.addfile(member, io.BytesIO(data))

            write(archive, 'old')
            with patch('tarfile.open', wraps=tarfile.open) as opened:
                self.assertEqual(BackupHealthService.manifest(archive)['created_at'], 'old')
                self.assertEqual(BackupHealthService.manifest(archive)['created_at'], 'old')
                self.assertEqual(opened.call_count, 1)
            replacement = Path(d) / 'next'
            write(replacement, 'new')
            os.utime(replacement, ns=(archive.stat().st_atime_ns,archive.stat().st_mtime_ns))
            replacement.replace(archive)
            self.assertEqual(BackupHealthService.manifest(archive)['created_at'], 'new')
            archive.write_bytes(b'broken archive')
            with self.assertRaises(tarfile.ReadError):
                BackupHealthService.manifest(archive)
