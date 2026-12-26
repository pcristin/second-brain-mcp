"""Bounded lexical MCP responses with snapshot-bound cursors."""
import hashlib
from .taxonomy_filters import TaxonomyFilter
from .gardening_renderers import canonical_json
from .review_pagination import _decode_cursor, _encode_cursor, _filter_digest

SEARCH_INPUT_PROPERTIES = {'query': {'type':'string','maxLength':2000},
    'limit': {'type':'integer','minimum':1,'maximum':25,'default':10},
    'cursor': {'type':'string','maxLength':2048}}


def _clip(text, budget):
    raw=str(text).encode('utf-8')
    return raw[:budget].decode('utf-8',errors='ignore')+('…' if len(raw)>budget else '')


def search_page(vault, kind, *, query, limit=10, cursor='', category=None, tags=None, tag_match='and', project=None):
    if type(limit) is not int or not 1 <= limit <= 25:raise ValueError('invalid_search_limit')
    selected=TaxonomyFilter.parse(category, tags, tag_match)
    project_filter = {"project": project} if project is not None else {}
    items=getattr(vault,kind)(query, **selected.kwargs, **project_filter)
    fingerprint=hashlib.sha256(canonical_json(items).encode()).hexdigest()
    filters=_filter_digest({'tool':kind,'query':query, **project_filter, **({'taxonomy': selected.identity} if selected.active else {})})
    offset=0
    base={'total':len(items),'next_cursor':'','snapshot_sha256':fingerprint,'candidate_limit':50,'status':'ok'}
    if cursor:
        try:payload=_decode_cursor(cursor)
        except ValueError:raise ValueError('invalid_search_cursor') from None
        if payload['filter_digest']!=filters:raise ValueError('search_cursor_query_mismatch')
        if payload['fingerprint']!=fingerprint:return {**base,'items':[],'status':'stale_cursor'}
        offset=payload['offset']
        if offset>len(items):raise ValueError('invalid_search_cursor')
    page=[]
    for item in items[offset:offset+limit]:
        snippets=[{**s,'text':_clip(s['text'],384)} for s in item['snippets'][:2]]
        page.append({**item,'title':_clip(item['title'],160),'snippets':snippets,
                     'matches':[s['text'] for s in snippets]})
    next_offset=offset+len(page)
    if next_offset<len(items):
        base['next_cursor']=_encode_cursor(fingerprint=fingerprint,filter_digest=filters,offset=next_offset)
    return {**base,'items':page}
