"""Reconstruct the complete long-context table independently of the encoder."""
import copy
import json
import unittest

from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.project_full_context import MAX_BYTES, STRATEGY, request
from second_brain_mcp.project_wire_evidence import compact_state, evidence_budget, measure
from second_brain_mcp.read_verification import POLICY, questions_for
from second_brain_mcp.typesafe_client import TypeSafeError, TypeSafeHttpClient
from test_project_wire_evidence import document


def restore(state):
    table = json.loads(state)
    sources = []
    for row in table['sources']:
        path, ref, attrs, title, created, updated, observed, links, meta, extra, text = row
        meta.update(table['attributes'][attrs])
        if title is True:
            title = text.lstrip().split('\n', 1)[0][2:]
        if updated is True:
            updated = created
        for name, value in zip(('title', 'created', 'updated', 'observed_at'),
                               (title, created, updated, observed), strict=True):
            if value is not None:
                meta[name] = value
        if links is not None:
            extra['project_memberships'] = [
                {'project_id': table['projects'][i], 'cites_self': True} for i in links]
        if ref is not None:
            extra['metadata_ref'] = ref
        sources.append(dict(path=path, text=text, metadata=meta, **extra))
    for key in ('attributes', 'projects', 'source_columns'):
        del table[key]
    return dict(table, sources=sources)


class ContextTableTests(unittest.TestCase):
    def setUp(self):
        self.model = 'jev-1.14.0'
        self.docs = [document(i) for i in range(400)]
        for i, doc in enumerate(self.docs):
            title = '庭 observation and watering instructions for plot ' + str(i)
            doc['metadata'].update(title=title, speaker='caretaker', speaker_role='owner',
                                   type='decision', created='2026-12-01', updated='2026-12-01',
                                   observed_at='2026-12-01T13:01:02+00:00')
            doc['text'] = '\n# ' + title + '\n' + doc['text'] + ' Other details.' * 24
        self.claim = dict(text='Square markers', citation_paths=[self.docs[-1]['path']])

    def prepare(self):
        return request(self.docs, self.claim, 'Markers?', '2027-01-10', self.model)

    def regular(self):
        original = dict(query='Markers?', requested_as_of='2027-01-10',
                        claims=[self.claim], sources=self.docs[-1:] + self.docs[:-1],
                        policy_version=POLICY)
        questions = questions_for([], [self.claim])
        digest = sha256(canonical_json(dict(state=original, questions=questions,
                                            model=self.model)).encode())
        return compact_state(original, digest)

    def test_lossless_rows_including_unusual_fields_and_unchanged_questions(self):
        self.docs[0]['metadata'].update(title='Different', updated='2026-12-17',
            observed_at='', valid_until='2027-02-01', supersedes='wiki/first.md',
            speaker='another', custom='"}],["', project_memberships_json='[{"custom":1}]')
        self.docs[0]['long_note'] = True
        self.docs[1]['metadata']['project_memberships_json'] = canonical_json([
            dict(project_id='garden', citations=[self.docs[0]['path']], decision_id='a' * 64)])
        self.docs[2]['metadata'] = {}
        self.docs[3]['metadata']['title'] = 'One\nTwo'
        self.docs[3]['text'] = '# One\nTwo\n' + self.docs[3]['text']
        self.docs[4]['metadata']['updated'] = 'true'
        before = copy.deepcopy(self.docs)
        state, questions, digest = self.prepare()
        self.assertEqual(STRATEGY, 'full-context-v3')
        self.assertIsInstance(state, str)
        self.assertEqual(self.docs, before)
        self.assertEqual(restore(state), self.regular())
        self.assertEqual(questions, questions_for([], [self.claim]))
        self.assertEqual(measure(state, questions, self.model)[1], digest)
        self.assertLess(measure(state, questions, self.model)[0],
                        measure(self.regular(), questions, self.model)[0])
        self.docs[1]['sha256'] = 'c' * 64
        self.assertNotEqual(self.prepare()[2], digest)

    def test_only_an_exact_opening_level_one_heading_can_stand_for_a_title(self):
        for doc, body in zip(self.docs, (
                '  \n# Title\n', '## Title\n', 'Intro\n# Title\n',
                '# Title extra\n', '# title\n', '# Title', '# Title\r\n')):
            doc['metadata']['title'] = 'Title'
            doc['text'] = body
        state, _, _ = self.prepare()
        # The last source is cited and therefore precedes the seven examples.
        titles = [row[3] for row in json.loads(state)['sources'][1:8]]
        self.assertEqual(titles, [True] + ['Title'] * 6)
        self.assertEqual(restore(state), self.regular())

    def test_escaped_transport_size_and_body_match_the_measured_request(self):
        state, questions, digest = self.prepare()
        sent = []

        def transport(url, body, headers, timeout):
            sent.append(json.loads(body))
            self.assertEqual(len(body), measure(state, questions, self.model)[0])
            self.assertLessEqual(len(body), MAX_BYTES)
            return 400, {}, b''

        client = TypeSafeHttpClient(api_key='test', model=self.model, transport=transport, long_context=True)
        with self.assertRaises(TypeSafeError):
            client.evaluate(state, questions)
        self.assertEqual(sha256(canonical_json(sent[0]).encode()), digest)
        self.assertEqual(restore(sent[0]['state']), self.regular())

    def test_admission_accepts_a_table_that_alone_fits_and_rejects_unique_oversize_data(self):
        for doc in self.docs:
            doc['metadata']['scope'] = 'x' * 1250
        self.assertGreater(measure(self.regular(), {}, self.model)[0], MAX_BYTES)
        self.assertTrue(all(map(evidence_budget(MAX_BYTES), self.docs)))
        self.assertEqual(restore(self.prepare()[0]), self.regular())
        for i, doc in enumerate(self.docs):
            doc['metadata']['scope'] = str(i) * 2000
        self.assertFalse(all(map(evidence_budget(MAX_BYTES), self.docs)))
        with self.assertRaisesRegex(ValueError, 'full_context_request_too_large'):
            self.prepare()

    def test_extra_quoting_can_make_the_ordinary_compact_request_smaller(self):
        for doc in self.docs:
            doc['text'] = '"' * 970
        state, _, _ = self.prepare()
        self.assertEqual(state, self.regular())
