"""Exact, source-bound evidence through the real read_page MCP handler."""
import hashlib
import jsonschema
from triage_test_support import GitVaultTestCase
from second_brain_mcp.tool_catalog import tool_definitions
from second_brain_mcp.tool_registry import build_tool_registry


class PageEvidenceTests(GitVaultTestCase):
    def read(self, **options):
        arguments = {'path': 'wiki/evidence.md', **options}
        tool = next(t for t in tool_definitions() if t['name'] == 'read_page')
        jsonschema.validate(arguments, tool['inputSchema'])
        result = build_tool_registry(self.vault)['read_page'].invoke(arguments)
        jsonschema.validate(result, tool['outputSchema'])
        return result

    def test_spans_preserve_unicode_and_cover_entire_returned_content(self):
        text = 'a' * 511 + 'Élan—Queue 👩🏽‍💻\r\nlowercase e\u0301.\rTail'
        self.write('wiki/evidence.md', text)
        result = self.read(include_spans=True)
        self.assertEqual(''.join(s['text'] for s in result['spans']),
                         'a' * 511 + 'Élan—Queue 👩🏽‍💻\nlowercase e\u0301.\nTail')
        self.assertEqual(result['spans'][0]['end'], 512)
        self.assertTrue(result['spans'][1]['text'].startswith('lan—Queue'))
        self.assertEqual(result['content_sha256'], hashlib.sha256(text.encode()).hexdigest())
        for span in result['spans']:
            self.assertEqual(span['path'], 'wiki/evidence.md')
            self.assertEqual(span['content_sha256'], result['content_sha256'])
            self.assertEqual(result['content'][span['start']:span['end']], span['text'])
        self.assertEqual(result, self.read(include_spans=True,
                                         expected_content_sha256=result['content_sha256']))

    def test_default_read_is_compatible_and_empty_page_has_no_spans(self):
        self.write('wiki/evidence.md', '')
        self.assertEqual(set(self.read()), {'content', 'content_sha256'})
        self.assertEqual(self.read(include_spans=True)['spans'], [])

    def test_file_byte_change_rejects_old_hash_even_when_visible_text_matches(self):
        self.write('wiki/evidence.md', 'Text\r\n')
        before = self.read(include_spans=True)
        self.write('wiki/evidence.md', 'Text\n')
        with self.assertRaisesRegex(ValueError, 'source_changed'):
            self.read(include_spans=True, expected_content_sha256=before['content_sha256'])
        after = self.read(include_spans=True)
        self.assertEqual(before['content'], after['content'])
        self.assertNotEqual(before['spans'][0]['id'], after['spans'][0]['id'])

    def test_same_content_in_different_pages_has_distinct_reference_identity(self):
        self.write('wiki/evidence.md', 'Exact text.')
        self.write('wiki/another.md', 'Exact text.')
        first = self.read(include_spans=True)
        other = self.read(path='wiki/another.md', include_spans=True)
        self.assertNotEqual(first['spans'][0]['id'], other['spans'][0]['id'])

    def test_private_and_traversal_paths_remain_blocked(self):
        self.write('raw/private/secret.md', 'Not exposed.')
        for path in ('raw/private/secret.md', '../outside.md'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.read(path=path, include_spans=True)

    def test_direct_service_rejects_invalid_options(self):
        self.write('wiki/evidence.md', 'Text')
        for options in ({'include_spans': 1}, {'expected_content_sha256': 'bad'},
                        {'expected_content_sha256': None}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.vault.read_page_snapshot('wiki/evidence.md', **options)
