"""Versioned, public discovery vocabulary; unknown tokens are proposals only.

catalog_snapshot() returns a detached inspection/export dictionary.
normalize_tag(value) and normalize_category(value) return a canonical ID or None.
catalog_matches(text, kind='tags') returns IDs grounded by whole phrase aliases.
proposed_tags(title, text, metadata, limit=16) returns bounded unapproved tokens;
callers may retain these locally for review, never use them as active labels.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import unicodedata


def normalize_phrase(value: str) -> str:
    """Normalize Unicode/case and interchangeable phrase separators."""
    return re.sub(r'[\s_-]+', ' ', unicodedata.normalize('NFKC', value).casefold()).strip()


_CATALOG = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))
_INDEX = {}
_ALIASES = {}
for _kind in ('categories', 'tags'):
    _INDEX[_kind] = {}
    _ALIASES[_kind] = {}
    for _entry in _CATALOG[_kind]:
        _id = _entry['id']
        if not re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', _id) or _id in _INDEX[_kind]:
            raise ValueError('invalid_catalog_id')
        if not all(_entry.get(k) for k in ('name_en', 'name_ru', 'definition', 'facet', 'categories')):
            raise ValueError('incomplete_catalog_entry')
        _INDEX[_kind][_id] = _entry
        for _alias in [_id, _entry['name_en'], _entry['name_ru'], *_entry['aliases']]:
            _key = normalize_phrase(_alias)
            if _ALIASES[_kind].get(_key, _id) != _id:
                raise ValueError('ambiguous_catalog_alias')
            _ALIASES[_kind][_key] = _id
if any(not set(e['categories']) <= _INDEX['categories'].keys()
       for k in _INDEX.values() for e in k.values()):
    raise ValueError('unknown_catalog_subject')
CATALOG_SHA256 = hashlib.sha256(json.dumps(_CATALOG, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def catalog_snapshot() -> dict:
    return deepcopy(_CATALOG)


def normalize_tag(value: str) -> str | None:
    return _ALIASES['tags'].get(normalize_phrase(value)) if isinstance(value, str) else None


def normalize_category(value: str) -> str | None:
    return _ALIASES['categories'].get(normalize_phrase(value)) if isinstance(value, str) else None


# The public vocabulary is immutable. Keep its whole-phrase patterns across
# requests without retaining query text or any matches from a previous caller.
_ALIAS_PATTERNS = {
    kind: [(re.compile(r'(?<!\w)' + re.escape(alias) + r'(?!\w)'), ident)
           for alias, ident in aliases.items()]
    for kind, aliases in _ALIASES.items()
}


def catalog_matches(text: str, kind='tags') -> list[str]:
    normalized = normalize_phrase(text)
    return sorted({ident for pattern, ident in _ALIAS_PATTERNS[kind] if pattern.search(normalized)})


_DISCARD = set('approved merged deployed completed pending active draft resolved pass passed failed review '
               'status privacy title type personal canonical global log scope yes no unclear true false '
               'the and for with from this that use using first second record records memory project '
               'cool good great best nice interesting saved all some about your notes note decision '
               'context my our find show please recipes recipe research '
               'это как или для все новый новая при минут минуту рецепт рецепты '.split())


def proposed_tags(title: str, text: str, metadata: dict, limit=16) -> list[str]:
    from .frontmatter import strip_frontmatter
    candidates = []
    raw = metadata.get('tags_json', metadata.get('tags', []))
    if isinstance(raw, str):
        try: raw = json.loads(raw)
        except ValueError: raw = []
    if isinstance(raw, list): candidates.extend(raw[:64])
    title_words = re.findall(r'[^\W_]+(?:-[^\W_]+)*', title.casefold())
    counts = Counter(re.findall(r'[^\W_]+(?:-[^\W_]+)*', strip_frontmatter(text).casefold()))
    candidates.extend(title_words)
    candidates.extend(word for word, count in counts.most_common(64) if count >= 2)
    result = set()
    for token in candidates:
        if not isinstance(token, str): continue
        token = normalize_phrase(token).replace(' ', '-')
        if not re.fullmatch(r'[^\W\d_][\w-]{2,47}', token): continue
        if token in _DISCARD or re.fullmatch(r'[a-f0-9]{12,}', token): continue
        if normalize_tag(token) or normalize_category(token): continue
        result.add(token)
    return sorted(result)[:max(0, min(64, limit))]
