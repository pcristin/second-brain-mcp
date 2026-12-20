"""Keep unchanged graph rows when a page's references grow."""
import json
from dataclasses import replace

from .claim_models import Entity, Relationship


def graph_additions(conn, page):
    """Return just new edges/aliases when every old row is still present.

    Existing claims can carry revised provenance and precedence, and ordinary
    edits can remove references. Both use the normal replacement path.
    """
    if conn.execute(
        "SELECT 1 FROM memory_claims WHERE source_path=? LIMIT 1", (page.path,)
    ).fetchone():
        return None
    old_aliases = set(conn.execute(
        "SELECT alias_key, entity_id, confidence FROM entity_aliases WHERE source_path=?", (page.path,)
    ))
    # SQLite replaces on the primary key in input order. Different spellings
    # of a link can share an edge_id, and aliases can repeat with new confidence.
    aliases = {a[:2]: a for a in page.aliases}.values()
    if not old_aliases.issubset(aliases):
        return None
    old_edges = {Relationship(*row) for row in conn.execute(
        "SELECT * FROM memory_edges WHERE source_path=?", (page.path,)
    )}
    edges = {e.edge_id: e for e in page.relationships}.values()
    if not old_edges.issubset(edges):
        return None
    return replace(page, aliases=tuple(a for a in aliases if a not in old_aliases),
                   relationships=tuple(e for e in edges if e not in old_edges))


def changed_entities(conn, page):
    if not page.entities:
        return page
    entity_ids = json.dumps([value.entity_id for value in page.entities])
    existing = {Entity(*row) for row in conn.execute(
        "SELECT * FROM memory_entities WHERE entity_id IN (SELECT value FROM json_each(?))",
        (entity_ids,)
    )}
    entities = {e.entity_id: e for e in page.entities}.values()
    return replace(page, entities=tuple(e for e in entities if e not in existing))
