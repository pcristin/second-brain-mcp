"""Validated optional discovery constraints; labels never change evidence trust."""
from dataclasses import dataclass
from threading import Lock
from .taxonomy_catalog import normalize_category, normalize_tag
from .memory_taxonomy import taxonomy_metadata


@dataclass(frozen=True)
class TaxonomyFilter:
    category: str | None = None
    tags: tuple[str, ...] = ()
    tag_match: str = 'and'

    @classmethod
    def parse(cls, category=None, tags=None, tag_match='and'):
        if not isinstance(tag_match, str) or tag_match not in ('and', 'or'):
            raise ValueError("tag_match must be 'and' or 'or'")
        canonical = None
        if category is not None:
            if not isinstance(category, str) or not (canonical := normalize_category(category)):
                raise ValueError('category must be a known nonblank catalog category')
        if tags is not None and (not isinstance(tags, list) or len(tags) > 16):
            raise ValueError('tags must be a list containing at most 16 catalog tags')
        selected = set()
        for tag in tags or []:
            if not isinstance(tag, str) or not (label := normalize_tag(tag)):
                raise ValueError('tags must contain known nonblank catalog tags')
            selected.add(label)
        return cls(canonical, tuple(sorted(selected)), tag_match)

    @property
    def active(self):
        return bool(self.category or self.tags)

    @property
    def identity(self):
        return {'category': self.category, 'tags': list(self.tags), 'tag_match': self.tag_match} if self.active else {}

    @property
    def kwargs(self):
        return self.identity

    def matches(self, metadata):
        if not self.active:
            return True
        labels = taxonomy_metadata(metadata)
        if self.category and self.category not in labels['categories']:
            return False
        selected = set(self.tags)
        actual = set(labels['tags'])
        return not selected or (selected <= actual if self.tag_match == 'and' else bool(selected & actual))

    def page_matches(self, root, path):
        from .frontmatter import parse_frontmatter
        import sqlite3
        try:
            target = (root/path).resolve()
            if not target.is_relative_to(root.resolve()):
                return False
            if path.startswith('raw/sources/capture-'):
                import hashlib
                from .source_connections import parse_raw_source
                from .capture_taxonomy import capture_taxonomy_metadata
                raw = target.read_bytes()
                document = parse_raw_source(path, path, raw)
                if document is None:
                    return False
                receipt = {'content_sha256': hashlib.sha256(raw).hexdigest(),
                           'payload_sha256': document.content_sha256}
                labels = capture_taxonomy_metadata(root, {path: receipt})
                return self.matches(labels.get(path, {}))
            return self.matches(parse_frontmatter(target.read_text(encoding='utf-8')) or {})
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, sqlite3.Error):
            return False


def constrain_paths(conn, allowed_paths, column='documents.path'):
    """Bind live eligible paths through a temporary relation before SQL caps."""
    if allowed_paths is None:
        return ''
    from .filter_snapshot import FilteredWikiSnapshot
    if isinstance(allowed_paths, FilteredWikiSnapshot):
        allowed_paths = allowed_paths.indexed_paths(conn)
    conn.execute('CREATE TEMP TABLE IF NOT EXISTS taxonomy_filter_paths (path TEXT PRIMARY KEY)')
    conn.execute('DELETE FROM taxonomy_filter_paths')
    conn.executemany('INSERT OR IGNORE INTO taxonomy_filter_paths VALUES (?)', ((p,) for p in allowed_paths))
    return f' AND {column} IN (SELECT path FROM taxonomy_filter_paths)'


def metadata_sql(selected, expression):
    """A parameterized predicate over canonical indexed taxonomy metadata."""
    clauses, values = [], []
    if selected.category:
        clauses.append(f"EXISTS (SELECT 1 FROM json_each({expression}, '$.categories') WHERE value=?)")
        values.append(selected.category)
    if selected.tags:
        tests = [f"EXISTS (SELECT 1 FROM json_each({expression}, '$.tags') WHERE value=?)" for _ in selected.tags]
        clauses.append('(' + (' AND ' if selected.tag_match == 'and' else ' OR ').join(tests) + ')')
        values.extend(selected.tags)
    return (' AND ' + ' AND '.join(clauses) if clauses else ''), values


FILTER_TOOLS = frozenset(('search_wiki', 'search_sources', 'semantic_search_wiki',
                          'hybrid_search_wiki', 'recall_context', 'answer_context'))
FILTER_PROPERTIES = {
    'category': {'type': ['string', 'null'], 'description': 'Exact catalog category (English/Russian aliases accepted).'},
    'tags': {'type': ['array', 'null'], 'items': {'type': 'string'}, 'maxItems': 16,
             'description': 'Strict catalog tags; category and tags combine with AND.'},
    'tag_match': {'type': 'string', 'enum': ['and', 'or'], 'default': 'and'},
}


def filter_arguments(arguments):
    selected = TaxonomyFilter.parse(**{k: arguments[k] for k in FILTER_PROPERTIES if k in arguments})
    return selected.kwargs


# At most one checked manifest for each projection. Entries contain path names
# and edges derived only from exact bytes; filesystem authority is always live.
_temporal_projections = {}
_temporal_projection_lock = Lock()


def temporal_filter_paths(context, *, check_all_paths):
    """Use the request's wiki snapshot to find trusted, same-scope successors."""
    from .frontmatter import parse_frontmatter
    from .temporal_selection import TRUSTED_SUPERSESSION_ZONES, frontmatter_path_list
    from .trust_policy import can_influence_default_recall, trust_zone_for_path
    from .vault_refresh import active_recall_refresh

    memo = active_recall_refresh(context.root)
    texts = memo.page_texts if memo is not None and memo.result else None
    if texts is None:
        # Direct ranking or an unavailable index still uses canonical Markdown.
        pages = _live_wiki_headers(context)
    else:
        pages = texts.items()

    identity = (memo.root, memo.fingerprint) if texts is not None and memo.fingerprint else None
    if identity:
        with _temporal_projection_lock:
            previous = _temporal_projections.get(check_all_paths)
            if previous and previous[0] == identity:
                return previous[1]

    trusted = set()
    reverse = {}
    for path, text in pages:
        if not check_all_paths and 'supersedes' not in text:
            continue
        metadata = parse_frontmatter(text) or {}
        zone = trust_zone_for_path(path, metadata)
        if metadata.get('retracted_at') or not can_influence_default_recall(zone):
            continue
        predecessors = ()
        if zone in TRUSTED_SUPERSESSION_ZONES and 'supersedes' in metadata:
            predecessors = frontmatter_path_list(text.replace('\r\n', '\n'), 'supersedes')
        if not check_all_paths and not predecessors:
            continue
        if check_all_paths:
            trusted.add(path)
        scope = str(metadata.get('scope') or 'global')
        for predecessor in predecessors:
            reverse.setdefault((scope, predecessor), []).append(path)
    projection = trusted, reverse
    if identity:
        with _temporal_projection_lock:
            _temporal_projections[check_all_paths] = identity, projection
    return projection


def _live_wiki_headers(context):
    for page in sorted((context.root / 'wiki').rglob('*.md')):
        path = page.relative_to(context.root).as_posix()
        try:
            with context.canonical_page(path).open(encoding='utf-8', errors='replace') as handle:
                if handle.readline() != '---\n':
                    yield path, ''
                    continue
                lines = ['---\n']
                for line in handle:
                    lines.append(line)
                    if line == '---\n':
                        break
            yield path, ''.join(lines)
        except (OSError, ValueError):
            continue
