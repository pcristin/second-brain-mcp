"""Bounded read-only workflow contracts."""
from .judgment_contracts import WORKFLOW_OUTPUT_SCHEMAS


def workflow_tools(annotations):
    def text(limit):return {'type':'string','minLength':1,'maxLength':limit}
    def paths(minimum=1,maximum=6):return {'type':'array','minItems':minimum,'maxItems':maximum,'uniqueItems':True,'items':text(512)}
    definitions=[
        ('assess_novelty','Assess Incoming Material','Compare a retained incoming wiki/raw/sources document with up to five canonical wiki sources: new fact, refinement, state change, repetition or mixed. Describes only supplied evidence; never promotes external claims or deletes archives.',{'source_path':text(512),'comparison_paths':paths(0,5)}),
        ('verify_consolidation','Verify Consolidation','Check an exact draft against up to six canonical source bodies for facts, qualifications, disagreements and grounding. safe_to_apply is a semantic check, not write authorization; keep source lineage and exact source hashes.',{'source_paths':paths(),'draft_text':text(12000)}),
        ('resolve_entity','Resolve Entity Identity','Disambiguate a contextual mention among up to six canonical entity evidence pages. Requires one strongly supported identity and rejection of alternatives; never persists aliases or merges entities. Name similarity alone is insufficient.',{'mention':text(200),'context':text(2000),'candidate_paths':paths()})]
    return [{'name':name,'title':title,'description':description+' Uses Jev within the shared budget and cache. No owner notifications; do not supply secrets.',
             'inputSchema':{'type':'object','properties':props,'required':list(props),'additionalProperties':False},
             'outputSchema':WORKFLOW_OUTPUT_SCHEMAS[name],'annotations':annotations(read_only=True,open_world=True)} for name,title,description,props in definitions]
