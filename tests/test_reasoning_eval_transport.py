import json
import unittest
from unittest.mock import patch
from second_brain_mcp import reasoning_eval_transport as t


class TransportTests(unittest.TestCase):
    def test_http_failure_never_reads_or_leaks_body(self):
        import urllib.error
        class Body:
            def read(self,*args):raise AssertionError('private error body read')
            def close(self):pass
        failure=urllib.error.HTTPError(t.ENDPOINT,401,'private error',{},Body())
        with patch('urllib.request.OpenerDirector.open',side_effect=failure):
            result=t.send({'model':'test'},'not-a-real-key')
        self.assertEqual(result['failure'],'http_401')
        self.assertNotIn('private',json.dumps(result));self.assertNotIn('not-a-real-key',json.dumps(result))

    def test_payload_and_auth_sent_only_to_fixed_endpoint(self):
        seen=[]
        class Reply:
            status=200
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,limit):return b'{"status":"completed"}'
        def opened(_self,request,**kwargs):
            seen.append((request.full_url,json.loads(request.data),request.get_header('Authorization')))
            return Reply()
        with patch('urllib.request.OpenerDirector.open',new=opened):result=t.send({'store':False},'test-key')
        self.assertEqual(seen,[(t.ENDPOINT,{'store':False},'Bearer test-key')])
        self.assertEqual(result['result']['status'],'completed')

    def test_timeout_and_malformed_response_are_sanitized_without_retry(self):
        with patch('urllib.request.OpenerDirector.open',side_effect=TimeoutError('private')) as mock:
            result=t.send({},'test');self.assertEqual(mock.call_count,1)
        self.assertEqual(result['failure'],'transport_error');self.assertNotIn('private',str(result))

    def test_pricing_uses_reported_tokens_and_long_context_multiplier(self):
        usage={'input_tokens':100000,'output_tokens':1000,'input_tokens_details':{'cached_tokens':10000}}
        self.assertAlmostEqual(t.cost(usage),.2425)
        usage={'input_tokens':300000,'output_tokens':1000,'input_tokens_details':{'cached_tokens':0}}
        self.assertAlmostEqual(t.cost(usage),1.5225)

    def test_missing_usage_cannot_be_charged_as_zero(self):
        for usage in [{},{'input_tokens':-1,'output_tokens':0},
                      {'input_tokens':1,'output_tokens':1,'input_tokens_details':{'cached_tokens':2}}]:
            with self.assertRaises(ValueError):t.cost(usage)

    def test_reservation_covers_both_input_and_maximum_output(self):
        payload={'input':'x'*300000,'max_output_tokens':24000}
        self.assertGreater(t.reserve(payload),2.04)

if __name__=='__main__':unittest.main()
