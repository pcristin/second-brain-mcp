from __future__ import annotations

import sqlite3
import struct
import tempfile
from pathlib import Path

from second_brain_mcp.server import Vault


PAGE = """---
title: {title}
type: project
status: active
privacy: personal
trust_zone: canonical
---

# {title}

{body}
"""

class RecallGenerationFixture:
    def make_vault(self) -> tuple[tempfile.TemporaryDirectory[str], Path, Vault]:
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        projects = root / "wiki" / "projects"
        projects.mkdir(parents=True)
        (projects / "changed.md").write_text(
            PAGE.format(title="Changed", body="Alpha original marker."),
            encoding="utf-8",
        )
        (projects / "stable.md").write_text(
            PAGE.format(title="Stable", body="Beta unchanged marker."),
            encoding="utf-8",
        )
        vault = Vault(root, embedding_model="test-model", embedding_dimensions=3)
        vault.rebuild_retrieval_index()
        return temp, root, vault

    @staticmethod
    def seed_chunk_embedding(vault: Vault, root: Path, rel_path: str) -> list[str]:
        database = root / ".second-brain-cache" / "retrieval.sqlite3"
        lineage = vault._embedding_lineage()
        with sqlite3.connect(database) as conn:
            rows = conn.execute(
                "SELECT chunk_id, embedding_hash FROM chunks WHERE path = ?",
                (rel_path,),
            ).fetchall()
            conn.executemany(
                """INSERT INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        chunk_id,
                        content_hash,
                        lineage.provider,
                        lineage.space_id,
                        vault._embedding_model(),
                        3,
                        struct.pack("<3f", 1.0, 0.0, 0.0),
                        "2026-09-23T00:00:00+00:00",
                    )
                    for chunk_id, content_hash in rows
                ],
            )
        return [str(row[0]) for row in rows]
