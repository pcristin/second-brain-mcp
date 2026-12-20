import copy
import unittest
from second_brain_mcp.tool_catalog_workflow import WORKFLOW_OUTPUT_SCHEMAS
from second_brain_mcp.tool_catalog_verification import VERIFICATION_OUTPUT_SCHEMA
from second_brain_mcp.read_verification import empty_response
from second_brain_mcp.schema_validation import validate_schema, SchemaValidationError


class JevContractHardeningTests(unittest.TestCase):
    def test_rejects_wrong_boolean_scores_hashes_and_status(self):
        good = {'status':'assessed','checks':{'grounding':{'judgment':'supported','confidence':.99,'selected_probability':.99}},
                'sources':[{'path':'wiki/a.md','content_sha256':'a'*64}], 'warnings':[], 'cache_hit':False,
                'request_sha256':'b'*64,'policy_version':'jev-workflow-v1','model':'jev-1.13.0',
                'safe_to_apply':True,'failed_checks':[],'draft_sha256':'c'*64,'source_retention_required':True}
        schema=WORKFLOW_OUTPUT_SCHEMAS['verify_consolidation']
        validate_schema(good,schema)
        for field,value in [('safe_to_apply','yes'),('status','success'),('sources',[{'path':'wiki/a.md','content_sha256':'no'}]),
                            ('checks',{'grounding':{'judgment':'supported','confidence':1.1,'selected_probability':.99}})]:
            with self.subTest(field=field), self.assertRaises(SchemaValidationError):
                validate_schema({**good,field:value},schema)

    def test_unchecked_sources_cannot_claim_usable_or_checked_without_scores(self):
        good=empty_response(['wiki/a.md'],[],'unavailable',['local_budget_exhausted'])
        validate_schema(good,VERIFICATION_OUTPUT_SCHEMA)
        for patch in ({'usable':True},{'judgment':'relevant'}):
            bad=copy.deepcopy(good);bad['sources'][0].update(patch)
            with self.subTest(patch=patch),self.assertRaises(SchemaValidationError):
                validate_schema(bad,VERIFICATION_OUTPUT_SCHEMA)

    def test_embedded_answer_verification_rejects_wrong_scores(self):
        from second_brain_mcp.tool_contracts import output_schema_for
        schema=output_schema_for('answer_context')['properties']['verification']
        bad=empty_response(['wiki/a.md'],[],'partial',[])
        bad['attempts']=[]
        bad['sources']=[{'path':'wiki/a.md','content_sha256':'a'*64,'judgment':'relevant',
                         'confidence':'high','selected_probability':.99,'usable':True}]
        with self.assertRaises(SchemaValidationError):validate_schema(bad,schema)
