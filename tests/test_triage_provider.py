import copy
import importlib.util
import json
import unittest
from unittest.mock import patch

class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.typesafe_client'),'TypeSafe client missing')
        from second_brain_mcp.typesafe_client import TypeSafeHttpClient,TypeSafeError
        self.Client,self.Error=TypeSafeHttpClient,TypeSafeError
        self.questions={'category':{'type':'choice','instructions':'Choose category','criteria':{'source_evidence':'External evidence','unclear':'Insufficient evidence'}}}
        self.response={'model':'jev-1.13.0','answers':{'category':{'type':'choice','choice':'source_evidence','probabilities':{'source_evidence':.97,'unclear':.03},'confidence':.96}},'usage':{'input_tokens':100,'output_tokens':0}}
        self.requests=[]

    def evaluate(self,response=None,status=200,headers=None):
        def transport(url,body,request_headers,timeout):
            self.requests.append((url,json.loads(body),request_headers,timeout))
            return status,headers or {},json.dumps(self.response if response is None else response).encode()
        client=self.Client(api_key='fixture-key',transport=transport)
        return client.evaluate({'text':'Non-sensitive evidence'},self.questions)

    def test_exact_choice_contract(self):
        result=self.evaluate()
        self.assertEqual(result['answers']['category']['choice'],'source_evidence')
        self.assertEqual(result['model'],'jev-1.13.0')
        self.assertEqual(self.requests[0][0],'https://api.typesafe.ai/v1/systemone')
        self.assertEqual(self.requests[0][1]['questions'],self.questions)
        self.assertEqual(self.requests[0][3],10)

    def test_redirect_is_rejected_without_second_request(self):
        with self.assertRaises(self.Error) as err:self.evaluate(status=302,headers={'Location':'https://attacker.invalid'})
        self.assertEqual(err.exception.code,'redirect')
        self.assertEqual(len(self.requests),1)

    def test_invalid_probability_or_model_is_rejected(self):
        mutations=[lambda r:r.update(model='jev-latest'),lambda r:r['answers'].update(extra=r['answers']['category']),lambda r:r['answers']['category'].pop('confidence'),lambda r:r['answers']['category'].update(confidence=float('nan')),lambda r:r['answers']['category'].update(confidence=True),lambda r:r['answers']['category']['probabilities'].update(unclear=.3),lambda r:r['answers']['category']['probabilities'].update(unknown=0),lambda r:r['answers']['category'].update(choice='unclear'),lambda r:r['usage'].update(input_tokens=True)]
        for change in mutations:
            with self.subTest(change=change):
                response=copy.deepcopy(self.response); change(response)
                with self.assertRaises(self.Error) as err:self.evaluate(response)
                self.assertEqual(err.exception.code,'invalid_response')

    def test_auth_error_contains_no_credential_or_response_body(self):
        with self.assertRaises(self.Error) as err:self.evaluate({'error':'private fixture-key private-archive'},status=401)
        self.assertEqual(err.exception.code,'auth')
        self.assertNotIn('fixture-key',str(err.exception))
        self.assertNotIn('private-archive',str(err.exception))

    def test_invalid_distribution_reports_only_a_safe_validation_reason(self):
        response=copy.deepcopy(self.response)
        response['answers']['category']['probabilities']['unclear']=.2
        with self.assertRaises(self.Error) as err:self.evaluate(response)
        self.assertEqual(err.exception.detail,'probability_mass')
        self.assertEqual(str(err.exception),'invalid_response')

    def test_retry_after_and_timeout(self):
        with self.assertRaises(self.Error) as err:self.evaluate(status=429,headers={'Retry-After':'120'})
        self.assertEqual(err.exception.retry_after_seconds,120)
        def timeout(*args):raise TimeoutError('private fixture-key')
        with self.assertRaises(self.Error) as err:self.Client(api_key='fixture-key',transport=timeout).evaluate({},self.questions)
        self.assertEqual(err.exception.code,'transient')
        self.assertNotIn('fixture-key',str(err.exception))

    def test_disabled_and_invalid_config_fail_closed(self):
        from second_brain_mcp.triage_config import TriageConfig
        with patch.dict('os.environ',{},clear=True):
            config=TriageConfig.from_environment()
            self.assertFalse(config.enabled)
            self.assertEqual(config.mode,'preview')
        with patch.dict('os.environ',{'SECOND_BRAIN_TRIAGE_ENABLED':'1','SECOND_BRAIN_TRIAGE_MODE':'unknown'},clear=True):
            config=TriageConfig.from_environment()
            self.assertFalse(config.enabled)
            self.assertEqual(config.error,'invalid_config')

    def test_missing_key_does_not_dispatch(self):
        with patch.dict('os.environ',{},clear=True):
            with self.assertRaises(self.Error) as err:self.Client(transport=lambda *args:self.fail('dispatched without key')).evaluate({},self.questions)
        self.assertEqual(err.exception.code,'not_configured')

    def test_existing_user_credential_name_is_supported(self):
        from second_brain_mcp.triage_config import TriageConfig
        with patch.dict('os.environ',{'TYPESAFE_AI_API_KEY':'fixture-key','SECOND_BRAIN_TRIAGE_ENABLED':'1'},clear=True):
            config=TriageConfig.from_environment()
            self.assertTrue(config.credential_fingerprint)
            result=self.Client(transport=lambda *args:(200,{},json.dumps(self.response).encode())).evaluate({},self.questions)
            self.assertEqual(result['model'],'jev-1.13.0')

class RetryFloorTests(__import__('unittest').TestCase):
    def test_long_retry_after_is_preserved(self):
        from second_brain_mcp.typesafe_client import _retry_after
        self.assertEqual(_retry_after({'Retry-After':'7200'}),7200)
