from pathlib import Path
import hashlib
import subprocess
import tempfile
import unittest
from second_brain_mcp.vault import Vault

class GitVaultTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git('init', '-q', '--initial-branch=main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.write('wiki/index.md', '# Wiki Index\n')
        self.write('wiki/log.md', '# Log\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'seed')
        self.vault = Vault(self.root, write_enabled=True, openai_enabled=False)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.PIPE).decode().strip()

    def write(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode() if isinstance(text, str) else text)
        return p

    def hash(self, path):
        return hashlib.sha256((self.root / path).read_bytes()).hexdigest()
