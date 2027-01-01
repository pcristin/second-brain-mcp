"""Large project payloads keep the same evidence and local identity checks."""
import copy
import json
import unittest

from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.project_full_context import MAX_BYTES, request
from second_brain_mcp.read_verification import questions_for
from second_brain_mcp.typesafe_client import TypeSafeError, TypeSafeHttpClient


def document(index):
    path = f'wiki/observations/plot-{index}.md'
    receipt = sha256(str(index).encode())
    metadata = {
        'title': f'Plot inspection {index}', 'scope': 'garden', 'status': 'active',
        'privacy': 'personal', 'review_required': 'false', 'trust_zone': 'canonical',
        'valid_until': '2027-02-10', 'retention': 'permanent', 'triage_category': 'project_context',
        'triage_decision_id': receipt, 'triage_operation_id': 'triage-' + receipt[:40],
        'taxonomy_version': 'subject-v2-0123456789abcdef',
        'project_memberships_json': canonical_json([dict(
            project_id='orchard', decision_id=receipt, citations=[path])]),
    }
    return dict(path=path, metadata=metadata, sha256=receipt,
                text='Soil moisture unchanged. ' * 63 + 'Correction. Only use square markers. 庭')


class ProjectWireEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.docs = [document(i) for i in range(400)]
        self.claim = {'citation_paths': [self.docs[-1]['path']], 'text': 'Use square markers.'}
        self.model = 'jev-1.14.0'

    def prepare(self):
        return request(self.docs, self.claim, 'Plot markers?', '2027-01-10', self.model)

    def test_pack_repeated_fields_and_keep_every_body_path_date_and_citation(self):
        before = copy.deepcopy(self.docs)
        state, questions, digest = self.prepare()
        self.assertEqual(self.docs, before)
        self.assertEqual(state['claims'], [self.claim])
        self.assertEqual(state['sources'][0]['path'], self.docs[-1]['path'])
        self.assertEqual(len(state['sources']), len(self.docs))
        self.assertEqual(set(questions), {'claim_0', 'citation_0'})
        original = questions_for([], [self.claim])
        self.assertEqual(questions, {key: original[key] for key in questions})
        self.assertEqual(len(state['shared_metadata']), 1)
        for raw, sent in zip(self.docs[-1:] + self.docs[:-1], state['sources'], strict=True):
            self.assertEqual((sent['path'], sent['text']), (raw['path'], raw['text']))
            self.assertNotIn('sha256', sent)
            restored = {**state['shared_metadata'][sent['metadata_ref']], **sent['metadata']}
            expected = {k: v for k, v in raw['metadata'].items()
                        if k not in {'triage_operation_id', 'triage_decision_id', 'project_memberships_json'}}
            self.assertEqual(restored, expected)
            self.assertEqual(sent['project_memberships'], [{'project_id': 'orchard', 'cites_self': True}])
        encoded = canonical_json({'state': state, 'questions': questions, 'model': self.model}).encode()
        self.assertEqual(digest, sha256(encoded))
        self.assertLess(len(encoded), len(canonical_json(self.docs).encode()) * .90)

    def test_only_recognized_bookkeeping_is_eligible_for_compaction(self):
        meta = self.docs[0]['metadata']
        meta.update(triage_decision_id='owner label', triage_operation_id='custom',
                    project_memberships_json='{"custom":"keep"}', valid_from='2026-11-12',
                    supersedes='wiki/earlier.md', custom='Do not plant yet.')
        linked = [self.docs[0]['path'], self.docs[1]['path']]
        self.docs[1]['metadata']['project_memberships_json'] = canonical_json([
            dict(citations=linked, project_id='garden', decision_id='a'*64)])
        self.docs[2]['metadata']['project_memberships_json'] = '[' * 2000
        state, _, _ = self.prepare()
        sent = state['sources'][1]
        self.assertEqual({**state['shared_metadata'][sent['metadata_ref']], **sent['metadata']}, meta)
        self.assertEqual(state['sources'][2]['project_memberships'][0]['citations'], linked)
        self.assertEqual(state['sources'][3]['metadata']['project_memberships_json'], '[' * 2000)

    def test_omitted_local_receipts_and_file_hashes_still_invalidate_request(self):
        first = self.prepare()[2]
        self.docs[0]['metadata']['triage_decision_id'] = 'e'*64
        second = self.prepare()[2]
        self.docs[0]['sha256'] = 'f'*64
        self.assertEqual(len({first, second, self.prepare()[2]}), 3)

    def test_only_the_packed_request_can_fit(self):
        for doc in self.docs:
            doc['text'] += 'More observations. ' * 22
        self.assertGreater(len(canonical_json(self.docs).encode()), MAX_BYTES)
        state, questions, _ = self.prepare()
        from test_project_context_table import restore
        decoded = restore(state) if isinstance(state, str) else state
        self.assertEqual({d['path']: d['text'] for d in decoded['sources']},
                         {d['path']: d['text'] for d in self.docs})
        wire = {'state': state, 'questions': questions, 'model': self.model}
        self.assertLessEqual(len(canonical_json(wire).encode()), MAX_BYTES)

    def test_unique_trust_and_classification_fields_stay_with_the_source(self):
        self.docs[0]['metadata']['triage_category'] = 'another category'
        self.docs[1]['metadata']['trust_zone'] = 'different'
        state, _, _ = self.prepare()
        for index in (0, 1):
            source = state['sources'][index + 1]
            self.assertNotIn('metadata_ref', source)
            for key in ('triage_category', 'trust_zone'):
                self.assertEqual(source['metadata'][key], self.docs[index]['metadata'][key])

    def test_long_context_transport_matches_measured_canonical_size(self):
        state, questions, _ = self.prepare()
        sent = []

        def transport(url, body, headers, timeout):
            sent.append(body)
            return 413, {}, b''

        client = TypeSafeHttpClient(api_key='test', model=self.model, transport=transport, long_context=True)
        with self.assertRaises(TypeSafeError):
            client.evaluate(state, questions)
        self.assertEqual(len(sent[0]), len(canonical_json(json.loads(sent[0])).encode()))
        self.assertLessEqual(len(sent[0]), MAX_BYTES)

    def test_small_request_unchanged_and_large_bodies_never_trimmed(self):
        self.docs = self.docs[-1:]
        state, _, _ = self.prepare()
        self.assertEqual(state['sources'], self.docs)
        self.assertNotIn('shared_metadata', state)
        self.docs[0]['text'] = 'x' * MAX_BYTES
        with self.assertRaisesRegex(ValueError, 'full_context_request_too_large'):
            self.prepare()
