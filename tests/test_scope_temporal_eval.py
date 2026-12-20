import copy
import unittest
from tests import test_natural_counterevidence_eval as natural_tests
from second_brain_mcp.scope_temporal import build_plan
from second_brain_mcp.temporal_counterevidence import build_plan as temporal


class ScopeEvaluationTests(natural_tests.NaturalEvaluationTests):
    def setUp(self):
        super().setUp()
        self.builders={'temporal_v2':temporal,'scope_time_v3':build_plan}
        args=dict(documents=self.packet['documents'],claim=self.packet['cases'][0]['claim'],
                  query=self.packet['cases'][0]['query'],as_of=self.packet['as_of'],model='jev-1.13.0')
        self.pre['plans']['R01']={arm:builder(**args) for arm,builder in self.builders.items()}

    def freeze(self):
        return self.module.freeze(self.packet,self.pre,self.labels,builders=self.builders)

    def test_full_agreement_preserves_full_corpus_and_labels_stay_out_of_requests(self):
        super().test_full_agreement_preserves_full_corpus_and_labels_stay_out_of_requests()
        self.assertEqual(set(self.freeze()['cases'][0]['plans']),set(self.builders))

    def test_both_distinct_reviewers_and_all_documents_required(self):
        self.labels[1]['reviewed_paths'].pop()
        with self.assertRaises(ValueError):self.freeze()

    def test_runner_is_bound_before_labeling(self):
        from scripts.eval_scope_temporal import freeze, prelabel
        pre=prelabel(self.packet)
        pre['implementation_hashes']['scripts/eval_scope_temporal.py']='changed'
        with self.assertRaises(ValueError):freeze(self.packet,pre,self.labels)
