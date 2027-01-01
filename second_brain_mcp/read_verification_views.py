"""Projection adapters: keep verified current facts separate from unchecked evidence."""
from .answer_service_context import VerifiedAnswerContext
from .read_verification import snapshot, unchanged, empty_response, verify, MAX_SOURCES, MAX_CLAIMS, SOURCE_CONFIDENCE_FLOOR, SOURCE_PROBABILITY_FLOOR


def candidates(recall):
    seen=set();items=[]
    for item in [*recall.get('recommended_context',[]),*recall.get('related_context',[])]:
        path=item.get('path','')
        if not path.startswith('wiki/') or path in seen or path in {'wiki/index.md','wiki/log.md'} or path.endswith('/index.md'):continue
        seen.add(path);items.append(item)
    return items


def verified_recall(vault,query,result,as_of='',selected=None):
    items=candidates(result)[:MAX_SOURCES]
    if not items:return result
    verification=verify(vault,query=query,evidence_paths=[i['path'] for i in items],as_of=as_of,allow_provider=False, **({'selected': selected} if selected else {}))
    result['verification']=verification
    assessments={s['path']:s for s in verification['sources']}
    recommended=[];demoted=[]
    for item in result['recommended_context']:
        a=assessments.get(item['path'],{})
        if a.get('judgment') in {'historical','irrelevant'} and a.get('confidence',0)>=SOURCE_CONFIDENCE_FLOOR and a.get('selected_probability',0)>=SOURCE_PROBABILITY_FLOOR:
            demoted.append({**item,'verification_state':a['judgment']})
        else:recommended.append(item)
    # Keep historical evidence inspectable; never destroy it or silently call it current.
    result['recommended_context']=sorted(recommended,key=lambda i:not assessments.get(i['path'],{}).get('usable',False))
    result['related_context']=[*demoted,*result.get('related_context',[])]
    return result


def verified_answer(context: "VerifiedAnswerContext",query,recall,limit,page_types=None, pinned=None, category=None, tags=None, tag_match="and", as_of="", fixed_evidence=None):
    from .answer_passages import AnswerPassages
    from .taxonomy_filters import TaxonomyFilter
    passages = AnswerPassages(query)
    selected = TaxonomyFilter.parse(category, tags, tag_match)
    items=candidates(recall)[:MAX_SOURCES]
    attempts=[];verification=None;citations=[]
    for attempt in range(1 if fixed_evidence is not None else 2):
        with context.verification.read_snapshot():
            citation_generation,citation_documents,_=snapshot(context.verification,[i['path'] for i in items])
            if fixed_evidence is not None and fixed_evidence != (citation_generation,{d['path']:d['sha256'] for d in citation_documents}):
                verification=empty_response([],[],'unavailable',['source_changed'],model=context.verification.config.model)
                items=[]
                break
            if pinned:
                citation_documents = [d for d in citation_documents if citation_generation == pinned.generation
                                      and pinned.hashes.get(d['path']) == d['sha256']]
            documents = {doc['path']: doc for doc in citation_documents}
            if pinned:
                items = [item for item in items if item['path'] in documents]
        # Work only on pinned strings outside the source lock. Verification
        # rechecks the generation and every source hash before calling Jev.
        citations = []
        for rank, item in enumerate(items, start=1):
            document = documents.get(item['path'])
            if not document or not context.has_answer_support(item):
                continue
            citation = context.answer_citation(item, rank, query, page_text=document['text'])
            if not citation['evidence']:
                continue
            citation = passages.choose(citation, document)
            if item.get('temporal_state') in {'past','superseded'}:
                from .temporal_selection import normalize_temporal_timestamp
                until = document['metadata'].get('valid_until')
                period = (' until ' + normalize_temporal_timestamp(until, field='valid_until')
                          if until else '')
                citation['evidence'] = f"Historical record{period}: " + citation['evidence']
            citations.append(citation)
            if len(citations) == MAX_CLAIMS:
                break
        if not citations:break
        claims=[{'text':c['evidence'],'citation_paths':[c['path']]} for c in citations]
        verification=verify(context.verification,query=query,evidence_paths=[i['path'] for i in items],claims=claims,
                            expected_evidence=(citation_generation, {d['path']: d['sha256'] for d in citation_documents}),
                            answer_only=True, as_of=as_of)
        if pinned:
            current_items = pinned.current(items)
            if len(current_items) != len(items):
                items = current_items
                citations = []
                verification = empty_response([], [], 'unavailable', ['source_changed'], model=context.verification.config.model)
                break
        attempts.append({'status':verification['status'],'request_sha256':verification['request_sha256']})
        accepted=[(c,a) for c,a in zip(citations,verification['claims']) if a['usable']]
        if accepted:
            accepted=accepted[:min(2,limit)]
            # Return the exact checked claim, not a fresh synthesis that could drop qualifiers.
            return {'mode':recall['mode'],'query':query,'status':'answered','missing_context':False,
                    'answer':' '.join(a['text'] for c,a in accepted),'citations':[c for c,a in accepted],
                    'top_candidate_paths':[i['path'] for i in items],
                    'missing_signals':[*recall.get('missing_signals',[]),*(['verification_partial'] if verification['status']!='verified' else [])],
                    'verification':{**verification,'attempts':attempts}}
        if fixed_evidence is not None or attempt or verification['status'] in {'unavailable','disabled','pending','unchecked'}:break
        expanded=context.recall_context(query,page_types=page_types,limit=10,include_recent=True,include_semantic=False,
                                        include_derived_signals=False,refresh_index=False,
                                        **({'as_of': as_of} if as_of else {}), **selected.kwargs)
        fresh=[i for i in candidates(expanded) if i['path'] not in {i['path'] for i in items}]
        if not fresh:break
        # Never displace competing evidence to make a second attempt pass.
        room = MAX_SOURCES - len(items)
        if not room:break
        items=[*items,*fresh[:room]]
    operational = verification and all(w.startswith('provider_') or w in {'local_budget_exhausted','verification_storage_unavailable','verification_unavailable','verification_in_progress','verification_not_requested','verification_disabled'} for w in verification['warnings'])
    if operational and verification['status'] in {'unavailable','disabled','pending','unchecked'} and citations and unchanged(context.verification,citation_generation,citation_documents):
        return {'mode':recall['mode'],'query':query,'status':'verification_unavailable','missing_context':False,
                'answer':'Sources were found, but their support for this answer could not be verified. Inspect unchecked_citations or retry verify_answer when verification is available.',
                'citations':[], 'unchecked_citations':citations,
                'top_candidate_paths':[i['path'] for i in items],
                'missing_signals':[*recall.get('missing_signals',[]),'verification_unavailable'],
                'verification':{**verification,'attempts':attempts}}
    return {'mode':recall['mode'],'query':query,'status':'missing_context','missing_context':True,
            'answer':'I could not verify an answer from the available sources. More evidence is needed.',
            'citations':[],'top_candidate_paths':[i['path'] for i in items],
            'missing_signals':[*recall.get('missing_signals',[]),'no_verified_support'],
            'verification':{**(verification or empty_response([],[],'unavailable',['no_candidates'], model=context.verification.config.model)),'attempts':attempts}}


def verified_briefing(vault, result, query, as_of, context_paths=None, expected_generation=None, request_limit=10, since='', evaluation_as_of=''):
    """Check bounded evidence without presenting incomplete checks as current truth."""
    from .verification_context import VerificationContext
    context = VerificationContext.from_source(vault)
    citations = {citation['id']: citation for citation in result['citations']}
    sections = ('current_decisions', 'next_actions')
    rows = [(section, item) for section in sections for item in result[section]]
    if not rows:
        return result
    selected, paths, claims = [], [], []
    # Reserve an opportunity for actions even when many decisions precede them.
    from itertools import zip_longest
    alternating = [entry for pair in zip_longest(
        [('current_decisions', item) for item in result['current_decisions']],
        [('next_actions', item) for item in result['next_actions']]) for entry in pair if entry]
    for section, item in alternating:
        bound = list(dict.fromkeys(citations[c]['path'] for c in item['citation_ids'] if c in citations))
        if (not bound or any(not path.startswith('wiki/') for path in bound)
                or len(claims) >= MAX_CLAIMS or len(item['text']) > 1200):
            continue
        combined = list(dict.fromkeys([*paths, *bound]))
        if len(combined) > MAX_SOURCES:
            continue
        paths = combined
        claims.append({'text': item['text'], 'citation_paths': bound})
        selected.append((section, item))
    competing = [c['path'] for c in result['citations'] if c['path'].startswith('wiki/')]
    required_paths = list(dict.fromkeys([*paths, *competing, *(context_paths or [])]))
    paths = required_paths[:MAX_SOURCES]
    restricted = 'briefing_evidence_excluded' in result.get('warnings', [])
    scan_incomplete = restricted or any(
        warning in {'document_scan_truncated', 'project_document_scan_truncated'}
        or warning.startswith('document_unreadable:')
        for warning in result.get('warnings', [])
    )
    # Even a few long notes can exceed the synchronous envelope. Only local
    # size rejections can go to the worker, never a provider's judgment.
    too_many = len(required_paths) > MAX_SOURCES
    if scan_incomplete or too_many:
        warnings = ['project_evidence_unavailable:source_excluded'] if restricted else []
        verification = empty_response([] if restricted else paths, claims, 'partial', warnings, model=context.config.model)
    elif paths:
        verification = verify(context, query=query, evidence_paths=paths, claims=claims,
                              as_of=evaluation_as_of or as_of, project_batch=True)
    else:
        verification = empty_response([], [], 'unavailable', ['no_verifiable_sources'], model=context.config.model)
    oversized = verification['warnings'] in (['request_too_large'], ['source_too_large'])
    indexed = not scan_incomplete and bool(claims) and (too_many or oversized)
    if indexed:
        from .project_state import indexed_verification
        verification = indexed_verification(
            context, query=query, as_of=as_of, claims=claims, paths=required_paths,
            project=result.get('project') or '', limit=request_limit, since=since,
            expected_generation=expected_generation, evaluation_as_of=evaluation_as_of)
    source_hashes = {source['path']: source['content_sha256']
                     for source in verification.get('sources', []) if source.get('content_sha256')}

    def citations_match(item):
        return all(cid in citations and citations[cid].get('content_sha256')
                   and citations[cid]['content_sha256'] == source_hashes.get(citations[cid]['path'])
                   for cid in item['citation_ids'])

    accepted = {id(item) for (_, item), decision in zip(selected, verification['claims'])
                if decision['usable'] and citations_match(item)}
    incomplete = scan_incomplete or (not indexed and any(path not in source_hashes for path in required_paths))
    if incomplete:
        accepted.clear()
        warnings = [*verification.get('warnings', []), 'briefing_counterevidence_incomplete']
        if len(required_paths) > MAX_SOURCES:
            warnings.append('briefing_context_limit')
        verification = {**verification, 'status': 'partial', 'warnings': warnings,
                        'coverage': {'requested_sources': len(required_paths),
                                     'examined_sources': len(source_hashes), 'complete': False}}
    changed = False
    if expected_generation is not None:
        with context.read_snapshot() as current_generation:
            changed = current_generation != expected_generation
        if changed:
            accepted.clear()
            verification = {**verification, 'status': 'unavailable',
                            'warnings': [*verification.get('warnings', []), 'briefing_source_changed']}
    # Consumers may inspect claims directly: their usable flags must agree with
    # the top-level decision to withhold, including hash mismatches and races.
    verification = {**verification, 'claims': [
        {**decision, 'usable': id(item) in accepted}
        for (_, item), decision in zip(selected, verification['claims'])
    ]}
    from .verification_inspection import briefing_diagnostics
    mismatches = {id(item) for _, item in selected if any(
        cid not in citations or (citations[cid]['path'] in source_hashes and
        citations[cid].get('content_sha256') != source_hashes[citations[cid]['path']])
        for cid in item['citation_ids'])}
    diagnostics, withheld = briefing_diagnostics(
        verification, selected, rows, accepted, mismatches=mismatches,
        incomplete=incomplete, changed=changed, indexed=indexed)
    for section in sections:
        result[section] = [item for item in result[section] if id(item) in accepted]
    result['verification'] = {**verification, 'checked_sections': list(sections),
                              'diagnostics': diagnostics, 'withheld_items': withheld}
    if withheld:
        result['warnings'] = list(dict.fromkeys([*result['warnings'], 'verification_partial']))
        result['coverage']['truncated'] = True
    return result
