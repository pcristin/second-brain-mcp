"""Local citation anchors over the existing read_page content representation.

Offsets are Unicode code points in returned content (universal newlines), not
bytes. The hash binds the exact stored bytes, including original line endings.
These references establish source identity, never semantic support or truth.
"""
import hashlib
import re


def validate_options(include_spans, expected_content_sha256):
    if type(include_spans) is not bool:
        raise ValueError('invalid_include_spans')
    if (not isinstance(expected_content_sha256, str)
            or (expected_content_sha256
                and not re.fullmatch('[0-9a-f]{64}', expected_content_sha256))):
        raise ValueError('invalid_expected_content_sha256')


def spans_for(path, content, digest):
    spans = []
    for start in range(0, len(content), 512):
        end = min(start + 512, len(content))
        identity = f'page-span-v1\0{path}\0{digest}\0{start}\0{end}'
        spans.append({
            'id': hashlib.sha256(identity.encode('utf-8')).hexdigest(),
            'path': path, 'content_sha256': digest,
            'start': start, 'end': end, 'text': content[start:end],
        })
    return spans
