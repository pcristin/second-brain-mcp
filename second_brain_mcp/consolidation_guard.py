"""Prepare semantic checks before entering the canonical operation lock."""
from .workflow_judgments import enabled, _snapshot
from .jev_metrics import record_judgment


def check_proposal(vault, proposal):
    if not enabled(vault) or proposal.get('kind')!='consolidate':return ''
    expected=proposal['expected_hashes']
    sources=[path for path,digest in expected.items() if digest is not None]
    targets=[path for path,digest in expected.items() if digest is None]
    if len(targets)!=1 or not isinstance(proposal.get('after'),dict):return 'consolidation_unverified'
    _,documents,warning=_snapshot(vault,sources)
    if warning:return 'consolidation_unverified'
    if any(doc['sha256']!=expected[doc['path']] for doc in documents):return 'stale_consolidation_evidence'
    try:result=vault.verify_consolidation(source_paths=sources,draft_text=proposal['after'][targets[0]])
    except (OSError,ValueError,RuntimeError):return 'consolidation_unverified'
    record_judgment(vault.root, 'consolidation_guard', result)
    if not result['safe_to_apply']:return 'consolidation_unverified'
    hashes={source['path']:source['content_sha256'] for source in result['sources']}
    if any(hashes.get(path)!=expected[path] for path in sources):return 'stale_consolidation_evidence'
    return ''
