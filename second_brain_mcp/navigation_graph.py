"""Extend a verified reference-only graph after a Markdown navigation append."""
import json

from .claim_extraction import extract_page_intelligence
from .claim_projection_delta import changed_entities


def apply_reference_append(conn, store, path, text, append):
    previous = text[:append.previous_end]
    suffix = text[append.previous_end:]
    # Neither a sentence nor a wikilink may start in the old body and finish
    # in the new section. Structured claim blocks have separate precedence.
    if (not previous.rstrip().endswith((".", "]"))
            or not suffix.lstrip("\n").startswith(("## ", "- [["))
            or previous.rfind("[[") > previous.rfind("]]")
            or "## Structured Claims" in text):
        return False
    stored = conn.execute("""SELECT title, trust_zone, retention FROM memory_pages
        WHERE source_path=? AND content_hash=? AND NOT EXISTS (
            SELECT 1 FROM memory_claims WHERE source_path=?)""",
        (path, append.previous_hash, path)).fetchone()
    if stored is None:
        return False

    # Read metadata, title, and full content identity from the source. Only
    # reference and sentence extraction is limited to the proven suffix.
    page = extract_page_intelligence(path, text, body=suffix)
    if page.claims or stored != (page.title, page.trust_zone, page.retention):
        return False
    page_id = page.entities[0].entity_id
    new_targets = {edge.target_entity_id for edge in page.relationships}
    if page_id in new_targets:
        return False
    if new_targets and conn.execute("""SELECT 1 FROM memory_edges WHERE source_path=?
          AND target_entity_id IN (SELECT value FROM json_each(?)) LIMIT 1""",
          (path, json.dumps(sorted(new_targets)))).fetchone():
        # A repeated spelling can collide with the effective last spelling.
        return False

    # Entities are shared across pages. If a different writer redefined one,
    # a full replacement would restore this page's spelling and attributes.
    # Validate the source-specific alias and reference before retaining them.
    drift = conn.execute("""SELECT 1 FROM memory_edges AS edge
        LEFT JOIN memory_entities AS target ON target.entity_id=edge.target_entity_id
        LEFT JOIN entity_aliases AS alias ON alias.alias_key=target.normalized_key
          AND alias.entity_id=target.entity_id AND alias.source_path=edge.source_path
        WHERE edge.source_path=? AND (edge.source_entity_id != ? OR edge.relation != 'references'
          OR edge.target_entity_id=? OR target.canonical_name IS NOT edge.target_name
          OR target.kind IS NOT 'page' OR target.protected IS NOT 0 OR alias.confidence IS NOT 1.0)
        LIMIT 1""", (path, page_id, page_id)).fetchone()
    if drift:
        return False
    store._insert_page_rows(conn, changed_entities(conn, page))
    return True
