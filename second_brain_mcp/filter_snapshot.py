"""Request-local source identities for searches crossing index and provider boundaries."""
import hashlib
from dataclasses import dataclass
from .verification_context import VerificationContext
from .triage_evidence import safe_evidence_path
from .frontmatter import parse_frontmatter
from .memory_paths import infer_page_type
from .trust_policy import can_influence_default_recall, trust_zone_for_path
from .vault_refresh import RetrievalPageRefresher


@dataclass(frozen=True)
class FilteredWikiSnapshot:
    context: VerificationContext
    generation: int
    hashes: dict[str, str]

    @classmethod
    def capture(cls, context, selected, *, page_types=(), scope=None, project_paths=None, project=None):
        with context.read_snapshot() as generation:
            if project is not None:
                from .project_catalog import resolve_recall_project
                _, project_paths = resolve_recall_project(context.root, project)
            hashes = {}
            paths = project_paths if project_paths is not None else (
                page.relative_to(context.root).as_posix() for page in (context.root / 'wiki').rglob('*.md')
            )
            for path in paths:
                try:
                    raw = safe_evidence_path(context.root, path).read_bytes()
                    metadata = parse_frontmatter(raw.decode('utf-8')) or {}
                except (OSError, UnicodeError, ValueError):
                    continue
                if (selected.matches(metadata) and not metadata.get('retracted_at')
                        and (not scope or str(metadata.get('scope') or 'global') == scope)
                        and (not page_types or (metadata.get('type') or infer_page_type(path)) in page_types)
                        and can_influence_default_recall(trust_zone_for_path(path, metadata))):
                    hashes[path] = hashlib.sha256(raw).hexdigest()
            return cls(context, generation, hashes)

    def matching_text(self, path):
        if path not in self.hashes:
            return None
        try:
            raw = safe_evidence_path(self.context.root, path).read_bytes()
            if hashlib.sha256(raw).hexdigest() == self.hashes[path]:
                return raw.decode('utf-8')
        except (UnicodeError, ValueError, OSError):
            pass
        return None

    def current(self, rows):
        with self.context.read_snapshot() as generation:
            if generation != self.generation:
                return []
            return [item for item in rows if self.matching_text(item['path']) is not None]

    def indexed_paths(self, conn):
        # The manifest and chunk rows must come from the same SQLite snapshot.
        if not conn.in_transaction:
            conn.execute('BEGIN')
        row = conn.execute("SELECT value FROM index_metadata WHERE key='wiki_page_hashes'").fetchone()
        manifest = RetrievalPageRefresher.decode_manifest(row[0]) if row else None
        return {path for path, digest in self.hashes.items() if (manifest or {}).get(path) == digest}
