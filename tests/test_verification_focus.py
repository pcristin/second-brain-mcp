"""Exact question bindings must not alter or silently replace source evidence."""
import importlib.util
from copy import deepcopy
import unittest
from unittest.mock import patch
from second_brain_mcp import assertion_verification as candidate
import test_assertion_verification as fixtures


class FocusTests(fixtures.AssertionVerificationTests):
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.verification_focus'), 'question binding missing')
        from second_brain_mcp import verification_focus
        return verification_focus

    def plan(self):
        return self.module().bind_plan(super().plan())

    def test_binding_uses_exact_span_ids_not_batch_positions_and_preserves_context(self):
        self.docs[1]['text']='\n\n'.join('Record '+str(i) for i in range(23))
        base=super().plan();plan=self.module().bind_plan(base)
        self.assertEqual(base['hashes'],plan['hashes'])
        self.assertEqual(base['tasks'][0],plan['tasks'][0])
        for old,new in zip(base['tasks'][1:],plan['tasks'][1:]):
            self.assertEqual(new['state'],old['state'])
            self.assertNotEqual(new['id'],old['id'])
            for key,q in new['questions'].items():
                focus=q['instructions']
                self.assertEqual(focus['question'],old['questions'][key]['instructions'])
                self.assertEqual(focus['claim_text'],self.claim['text'])
                self.assertEqual(focus['comparison'],self.comparison)
                if new['phase']=='assertions':
                    span=next(s for s in new['state']['assertion_spans'] if key==f"relation_{s['id']}")
                    self.assertEqual(focus['target_span'],span)
                    self.assertEqual(focus['target_path'],'wiki/other.md')
        self.assertTrue(candidate.summarize(plan,self.receipts(plan))['usable'])

    def test_bad_offsets_duplicate_ids_and_stale_plan_cannot_bind(self):
        m=self.module()
        for mutation in ['offset','text','duplicate','plan']:
            plan=super().plan();t=next(t for t in plan['tasks'] if t['phase']=='assertions')
            if mutation=='offset':t['state']['assertion_spans'][0]['start']=1
            if mutation=='text':t['state']['assertion_spans'][0]['text']='Different evidence'
            if mutation=='duplicate':t['state']['assertion_spans'][1]['id']=0
            if mutation=='plan':plan['hashes'].clear()
            with self.assertRaises(ValueError):m.bind_plan(plan)
            if mutation!='plan':
                # Even a freshly hashed request with an invalid source slice must fail.
                t=candidate.task(t,t['state'],t['questions'],t['phase'],plan['model'])
                with self.assertRaises(ValueError):m.bind_task(t,plan['model'])

    def test_binding_expansion_cannot_bypass_byte_limit(self):
        m=self.module();base=super().plan()
        t=next(t for t in base['tasks'] if t['phase']=='assertions')
        with patch.object(candidate,'MAX_REQUEST_BYTES',t['bytes']+1):plan=m.bind_plan(base)
        self.assertFalse(candidate.summarize(plan,self.receipts(plan))['coverage']['complete'])

    def test_empty_assertion_batch_cannot_erase_required_judgment(self):
        m=self.module();base=super().plan()
        t=deepcopy(next(t for t in base['tasks'] if t['phase']=='assertions'))
        t['state']['assertion_spans']=[]
        t=candidate.task(t,t['state'],{},t['phase'],base['model'])
        with self.assertRaises(ValueError):m.bind_task(t,base['model'])
