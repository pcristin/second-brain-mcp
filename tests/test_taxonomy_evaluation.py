import unittest


class EvaluationTests(unittest.TestCase):
    def test_wrong_accepted_label_blocks_automatic_validation(self):
        from second_brain_mcp.taxonomy_evaluation import summarize_evaluation
        rows = [{'eligible': True, 'correct': True, 'coverage': {'complete': True}}] * 49 + [{'eligible': True, 'correct': False}]
        report = summarize_evaluation(rows, 'jev-1.14.0')
        self.assertFalse(report['valid'])
        self.assertEqual(report['incorrect_auto'], 1)

    def test_abstentions_do_not_count_as_accuracy_or_eligible_actions(self):
        from second_brain_mcp.taxonomy_evaluation import summarize_evaluation
        rows = [{'eligible': True, 'correct': True, 'coverage': {'complete': True}}] * 19 + [{'eligible': False, 'correct': False, 'coverage': {'complete': True}}] * 31
        self.assertFalse(summarize_evaluation(rows, 'jev-1.14.0')['valid'])
        rows[19] = {'eligible': True, 'correct': True, 'coverage': {'complete': True}}
        self.assertTrue(summarize_evaluation(rows, 'jev-1.14.0')['valid'])

    def test_frozen_expected_aliases_are_normalized_before_scoring(self):
        from second_brain_mcp.taxonomy_evaluation import evaluate_case
        from test_controlled_taxonomy_evidence import response
        class Client:
            model = 'jev-1.14.0'
            def evaluate(self, state, questions):
                positive = {'category_technology'} | {qid for qid, q in questions.items()
                    if qid.startswith('tag_') and q['instructions']['tag'] == 'deployment'}
                return {**response(questions, positive), 'model': self.model, 'usage': {'input_tokens': 100}}
        case = {'id': 'deployment', 'title': 'Software deployment', 'text': 'Software deployment.',
                'category': 'Технологии', 'allowed_tags': ['software-deployment'], 'required_tags': ['software-deployment']}
        original = dict(case)
        result = evaluate_case(Client(), case)
        self.assertTrue(result['correct'])
        self.assertEqual(result['tags'], ['deployment'])
        self.assertEqual(case, original)

    def test_missing_reference_labels_are_recall_losses_not_wrong_accepted_labels(self):
        from second_brain_mcp.taxonomy_evaluation import summarize_evaluation
        rows=[{'eligible':True,'correct':False,'incorrect_labels':False,'category_fn':1,'category_fp':0,'tag_fp':0,'coverage':{'complete':True}}]*50
        report=summarize_evaluation(rows,'jev-1.14.0')
        self.assertTrue(report['valid']);self.assertEqual(report['incorrect_auto'],0)
        self.assertEqual(report['exact_reference_agreement'],0)
        rows[0]={**rows[0],'incorrect_labels':True,'tag_fp':1}
        self.assertFalse(summarize_evaluation(rows,'jev-1.14.0')['valid'])

    def test_evaluate_case_separates_missing_categories_from_unsupported_predictions(self):
        from second_brain_mcp.taxonomy_evaluation import evaluate_case
        from test_controlled_taxonomy_evidence import response
        class Client:
            model='jev-1.14.0'
            def evaluate(self,state,questions):
                return {**response(questions,{'category_technology'}),'model':self.model,'usage':{'input_tokens':100}}
        row=evaluate_case(Client(),{'id':'omission','title':'Software','text':'Software',
                                    'categories':['technology','work'],'allowed_tags':[]})
        self.assertFalse(row['correct']);self.assertFalse(row['incorrect_labels'])
        self.assertEqual(row['category_fn'],1);self.assertEqual(row['category_fp'],0)

    def test_synthetic_cases_aggregate_all_passages_before_accepting(self):
        from second_brain_mcp.taxonomy_evaluation import evaluate_case
        from test_controlled_taxonomy_evidence import response
        calls=[]
        class Client:
            model='jev-1.14.0'
            def evaluate(self,state,questions):
                calls.append(state['evidence'])
                positive={'category_technology'} if 'Software' in state['evidence'] else {'category_work'}
                return {**response(questions,positive),'model':self.model,'usage':{'input_tokens':10}}
        row=evaluate_case(Client(),{'id':'passages','title':'Mixed','text':'Software '+('x'*5000),
                                    'categories':['technology','work'],'allowed_tags':[]})
        self.assertEqual(len(calls),2);self.assertTrue(row['correct'])
        self.assertTrue(row['coverage']['complete']);self.assertEqual(row['coverage']['passages'],2)

    def test_explicit_incomplete_coverage_cannot_validate_even_without_wrong_labels(self):
        from second_brain_mcp.taxonomy_evaluation import summarize_evaluation
        rows=[{'eligible':True,'correct':True,'incorrect_labels':False}]*49
        rows.append({'eligible':True,'correct':True,'incorrect_labels':False,'coverage':{'complete':False}})
        self.assertFalse(summarize_evaluation(rows,'jev-1.14.0')['valid'])
