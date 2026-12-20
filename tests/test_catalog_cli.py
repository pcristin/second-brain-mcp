"""The combined operator preflights captures before any wiki mutation."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from second_brain_mcp.catalog_cli import main
from second_brain_mcp.catalog_normalization import seal
from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
from second_brain_mcp.taxonomy_catalog import CATALOG_SHA256


class CatalogCliTests(unittest.TestCase):
    def test_stale_capture_manifest_aborts_before_wiki_apply(self):
        from test_catalog_capture_normalization import CaptureNormalizationTests
        from second_brain_mcp.catalog_normalization import plan_wiki_normalization
        from second_brain_mcp.catalog_capture_normalization import plan_capture_normalization
        import subprocess
        import sqlite3
        fixture=CaptureNormalizationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        root=fixture.root;(root/'wiki').mkdir();page=root/'wiki/page.md'
        before=b'---\ntitle: Deployment\ntags_json: ["software-deployment"]\n---\nBody'
        page.write_bytes(before)
        for args in [('init','-q'),('config','user.name','Test'),('config','user.email','test@example.invalid'),
                     ('add','wiki'),('commit','-qm','seed')]:
            subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
        manifest=root/'plan.json';manifest.write_text(json.dumps(seal({'kind':'catalog-legacy-normalization','root':str(root),
            'version':TAXONOMY_VERSION,'catalog_sha256':CATALOG_SHA256,'wiki':plan_wiki_normalization(root),
            'captures':plan_capture_normalization(root)})))
        with sqlite3.connect(fixture.database) as db:db.execute('UPDATE capture_taxonomy SET scope="changed"')
        with self.assertRaises(ValueError):main(['apply','--manifest',str(manifest),'--backup',str(root/'backup'),
                                                '--output',str(root/'receipt')])
        self.assertEqual(page.read_bytes(),before)

    def test_inspection_exports_public_catalog_without_vault_or_provider(self):
        output=StringIO()
        with redirect_stdout(output):self.assertEqual(main(['inspect','--format','json']),0)
        value=json.loads(output.getvalue());self.assertEqual(len(value['catalog']['categories']),12)
        self.assertEqual(len(value['catalog']['tags']),214)
