"""Bounded, read-only discovery of the packaged approved memory vocabulary."""
from .memory_taxonomy import TAXONOMY_VERSION
from .taxonomy_catalog import CATALOG_SHA256, catalog_matches, catalog_snapshot, normalize_category


FILTER_SELECTION_RULES = (
    'Preserve the original query; leave filters unset for ambiguous intent. '
    'Never invent tags, select every category tag, or silently relax explicit user constraints after no matches.'
)


CATALOG_GUIDANCE = (
    "Before choosing optional category/tag filters, discover valid IDs and definitions with "
    "get_memory_catalog; reuse a known unchanged catalog within the conversation. "
    "Filter the requested subject, not incidental mentions. For 'show me cool recipes', use "
    "category='recipes', preserve the original query and leave tags empty; add lamb/oven only "
    "when requested. Never invent a 'cool' tag or select every tag listed for a category. "
    "Use and for required tags, or for alternatives. Leave filters unset for ambiguous intent; "
    "never silently relax explicit user constraints after no matches. Tag-category associations "
    "are discovery hints, not a whitelist; look up tags globally when needed. "
)


def get_memory_catalog(category=None, query='', limit=25, offset=0):
    """Return detached public labels; never inspect memories or call providers."""
    canonical = None
    if category is not None:
        if not isinstance(category, str) or not (canonical := normalize_category(category)):
            raise ValueError('category must be a known nonblank catalog category')
    if not isinstance(query, str) or len(query) > 2000:
        raise ValueError('query must be a string of at most 2000 characters')
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('limit must be an integer between 1 and 100')
    if type(offset) is not int or offset < 0:
        raise ValueError('offset must be a nonnegative integer')
    catalog = catalog_snapshot()
    matches = set(catalog_matches(query)) if query.strip() else None
    tags = sorted((tag for tag in catalog['tags']
                   if (canonical is None or canonical in tag['categories'])
                   and (matches is None or tag['id'] in matches)), key=lambda tag: tag['id'])
    end = offset + limit
    return {
        'catalog_version': TAXONOMY_VERSION, 'catalog_sha256': CATALOG_SHA256,
        'category': canonical, 'categories': sorted(catalog['categories'], key=lambda entry: entry['id']),
        'tags': tags[offset:end], 'total_tags': len(tags), 'limit': limit, 'offset': offset,
        'next_offset': end if end < len(tags) else None,
    }


def _object(properties, required):
    return {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}


_STRINGS = {'type': 'array', 'items': {'type': 'string'}}
_ENTRY = _object({
    'id': {'type': 'string', 'pattern': '^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$'},
    'name_en': {'type': 'string'}, 'name_ru': {'type': 'string'},
    'aliases': _STRINGS, 'definition': {'type': 'string'},
    'facet': {'type': 'string'}, 'categories': _STRINGS,
}, ['id', 'name_en', 'name_ru', 'aliases', 'definition', 'facet', 'categories'])
CATALOG_OUTPUT_SCHEMA = _object({
    'catalog_version': {'type': 'string'},
    'catalog_sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
    'category': {'type': ['string', 'null']},
    'categories': {'type': 'array', 'items': _ENTRY},
    'tags': {'type': 'array', 'items': _ENTRY, 'maxItems': 100},
    'total_tags': {'type': 'integer', 'minimum': 0},
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
    'offset': {'type': 'integer', 'minimum': 0},
    'next_offset': {'type': ['integer', 'null'], 'minimum': 0},
}, ['catalog_version', 'catalog_sha256', 'category', 'categories', 'tags',
    'total_tags', 'limit', 'offset', 'next_offset'])


def catalog_tool(annotations):
    return {
        'name': 'get_memory_catalog',
        'description': (
            'Discover approved memory category/tag IDs, bilingual names, aliases and definitions '
            'before choosing search filters. All categories are returned; tags are paged in ID '
            'order. Optional category narrows tags by catalog association, not actual memory usage '
            'or legal combinations. Query returns approved tag names/aliases mentioned in the text; '
            'unknown words do not create tags. Omit query to browse; use next_offset to continue. '
            'For cool recipes choose the recipes category without inventing a cool tag. '
            'This static public catalog reads no memories and calls no provider. '
        ) + FILTER_SELECTION_RULES,
        'inputSchema': _object({
            'category': {'type': ['string', 'null'], 'description': 'Optional catalog category ID or English/Russian alias.'},
            'query': {'type': 'string', 'maxLength': 2000, 'default': '',
                      'description': 'Text mentioning tag IDs/names/aliases; empty lists tags.'},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 25},
            'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
        }, []),
        'outputSchema': CATALOG_OUTPUT_SCHEMA,
        'annotations': annotations(read_only=True, destructive=False, open_world=False),
    }
