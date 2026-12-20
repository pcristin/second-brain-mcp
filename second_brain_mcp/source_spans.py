"""Lossless, request-bound source spans for evaluation citations."""
from hashlib import sha256
from . import reasoning_verifier as base

SIZE = 512


def catalog(documents):
    result = {}
    for document in documents:
        source = document['text']
        fingerprint = sha256(source.encode('utf-8')).hexdigest()
        for index, start in enumerate(range(0, len(source), SIZE)):
            end = min(start + SIZE, len(source))
            key = f"{document['id']}:{index}"
            if key in result:
                raise ValueError('duplicate_span_id')
            result[key] = {'source_id':document['id'], 'start':start, 'end':end,
                           'text':source[start:end], 'source_sha256':fingerprint}
    return result


def segmented(documents, spans):
    return [{k:v for k,v in doc.items() if k != 'text'} | {
        'segments':[{'id':key, 'text':span['text']} for key,span in spans.items()
                    if span['source_id'] == doc['id']]} for doc in documents]


def resolve(references, spans):
    if not isinstance(references, list):
        raise ValueError('invalid_references')
    quotes, anchors = [], []
    for ref in references:
        base._keys(ref, ('source_id','span_id'))
        span = spans[ref['span_id']]
        if span['source_id'] != ref['source_id']:
            raise ValueError('span_source_mismatch')
        quotes.append({'source_id':span['source_id'], 'text':span['text']})
        anchors.append({'span_id':ref['span_id'], **span})
    return quotes, anchors
