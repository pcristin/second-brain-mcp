"""Date arithmetic must never infer effective dates or silently widen precision."""
import unittest
from second_brain_mcp import temporal_witnesses as w

class TemporalWitnessTests(unittest.TestCase):
    def test_candidates_preserve_offsets_and_ignore_invalid_calendar_dates(self):
        text='Published 2026-02-30. Effective 2026-03-02, checked 2026-03-04T12:00:00+02:00.'
        rows=w.candidates(text)
        self.assertEqual([r['text'] for r in rows],['2026-03-02','2026-03-04T12:00:00+02:00'])
        self.assertEqual(rows[0]['lower'],'2026-03-01T10:00:00+00:00')
        self.assertEqual(rows[0]['upper'],'2026-03-03T12:00:00+00:00')
        self.assertEqual(rows[1]['lower'],'2026-03-04T10:00:00+00:00')
        self.assertEqual(rows[1]['lower'],rows[1]['upper'])
        for row in rows:self.assertEqual(text[row['start']:row['end']],row['text'])

    def test_unknown_timezone_is_not_silently_utc_or_a_day(self):
        self.assertEqual(w.candidates('Change: 2026-03-04T12:00:00.'),[])

    def test_unsupported_timestamp_suffix_is_not_discarded(self):
        for text in ('2026-03-02T12:00:00+00:00:30',
                     '2026-03-02T12:00:00+00:00:garbage',
                     '2026-03-02T12:00:00+00:00.5',
                     '2026-03-02T12:00:00+00:00,5',
                     '2026-03-02T12:00:00.123456789Z'):
            self.assertEqual(w.candidates(text), [], text)
        self.assertEqual(len(w.candidates('Effective 2026-03-02T12:00:00Z. Next sentence.')),1)

    def test_named_dates_and_non_english_dates_have_same_precision(self):
        rows=w.candidates('March 2, 2026; 2 March 2026; 2 марта 2026')
        self.assertEqual(len(rows),3)
        self.assertEqual({r['lower'] for r in rows},{'2026-03-01T10:00:00+00:00'})
        self.assertEqual({r['upper'] for r in rows},{'2026-03-03T12:00:00+00:00'})

    def test_future_start_is_inactive_but_same_day_start_is_uncertain(self):
        start=w.candidates('2026-03-02')[0]
        self.assertEqual(w.status(start,None,'2026-03-01T09:59:59Z',end_kind='open'),'inactive')
        self.assertEqual(w.status(start,None,'2026-03-01T12:00:00Z',end_kind='open'),'unresolved')
        self.assertEqual(w.status(start,None,'2026-03-02T12:00:00Z',end_kind='open'),'unresolved')
        self.assertEqual(w.status(start,None,'2026-03-03T12:00:00Z',end_kind='open'),'active')

    def test_absent_end_does_not_prove_an_open_interval(self):
        start=w.candidates('2026-03-02T09:00:00Z')[0]
        self.assertEqual(w.status(start,None,'2026-03-03T00:00:00Z',end_kind='unknown'),'unresolved')
        end=w.candidates('2026-03-05T00:00:00Z')[0]
        self.assertEqual(w.status(start,end,'2026-03-03T00:00:00Z',end_kind='unknown'),'unresolved')

    def test_exact_end_is_exclusive_and_day_end_retains_uncertainty(self):
        start=w.candidates('2026-03-01T00:00:00Z')[0]
        end=w.candidates('2026-03-02T12:00:00Z')[0]
        self.assertEqual(w.status(start,end,'2026-03-02T11:59:59Z',end_kind='dated'),'active')
        self.assertEqual(w.status(start,end,'2026-03-02T12:00:00Z',end_kind='dated'),'inactive')
        end=w.candidates('2026-03-02')[0]
        self.assertEqual(w.status(start,end,'2026-03-02T12:00:00Z',end_kind='dated'),'unresolved')

    def test_malformed_or_inverted_witness_does_not_clear_evidence(self):
        start=w.candidates('2026-03-04')[0];end=w.candidates('2026-03-02')[0]
        self.assertEqual(w.status(start,end,'2026-03-06T12:00:00Z',end_kind='dated'),'unresolved')
        with self.assertRaises(ValueError):w.status(start,None,'2026-03-06T12:00:00',end_kind='open')

    def test_selection_requires_both_gates_and_known_exact_candidate(self):
        rows=w.candidates('Effective 2026-03-02. Published 2026-03-01.')
        answer={'choice':rows[0]['id'],'confidence':.95,'probabilities':{rows[0]['id']:.98}}
        self.assertEqual(w.selected(rows,answer),rows[0])
        self.assertIsNone(w.selected(rows,answer|{'confidence':.94}))
        self.assertIsNone(w.selected(rows,answer|{'probabilities':{rows[0]['id']:.94}}))
        self.assertIsNone(w.selected(rows,{'choice':'invented','confidence':1,'probabilities':{'invented':1}}))
        self.assertIsNone(w.selected(rows,{'choice':'missing','confidence':1,'probabilities':{'missing':1}}))

    def test_selection_question_retains_full_body_and_validates_anchor(self):
        source='Published 2026-03-01. Policy starts 2026-03-02. Other details remain.'
        state,question=w.question(source,22,48,'effective_start')
        self.assertEqual(state['source'],source)
        self.assertEqual(state['assertion']['text'],'Policy starts 2026-03-02. ')
        self.assertIn('missing',question['criteria']);self.assertIn('ambiguous',question['criteria'])
        with self.assertRaises(ValueError):w.question(source,-1,46,'effective_start')
        with self.assertRaises(ValueError):w.question(source,0,10,'publication_date')

if __name__=='__main__':unittest.main()
