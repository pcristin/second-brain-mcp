"""Private stdio entrypoint for disposable Second Brain and Basic Memory library sessions."""
from __future__ import annotations

import asyncio
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sqlite3
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[3]
PROJECT = Path.cwd() / "project"


def clip(path, passages, budget):
    shown = []
    truncated = False
    for text in passages:
        if text:
            truncated |= len(text) > budget
            shown.append(text[:budget])
            budget -= len(shown[-1])
    return {"path": path, "passages": shown, "truncated": truncated}


class Second:
    async def open(self):
        sys.path.insert(0, str(ROOT))
        from second_brain_mcp.vault import Vault

        self.vault = Vault(PROJECT, openai_enabled=False)
        return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]

    async def index(self):
        self.vault.rebuild_retrieval_index()

    def inspect(self):
        with sqlite3.connect(self.vault._retrieval_db_path().as_uri() + "?mode=ro", uri=True) as db:
            paths = [r[0] for r in db.execute("SELECT path FROM documents")]
            hashes = json.loads(dict(db.execute("SELECT * FROM index_metadata"))["wiki_page_hashes"])
        return [[path, hashes[path]] for path in paths]

    async def search(self, query, k, budget):
        result = self.vault.recall_context(query, mode="fast", limit=k, include_recent=False, include_semantic=False)
        hits = [clip(hit["path"], [hit.get("snippet"), hit.get("additional_excerpt")], budget)
                for hit in result["recommended_context"]]
        return {"hits": hits, "degraded": bool(result.get("degraded"))}

    async def close(self):
        pass


class Basic:
    async def open(self):
        from basic_memory import db
        from basic_memory.config import ConfigManager
        from basic_memory.index.local_project import LocalProjectIndexRuntimeFactory, run_local_project_index_for_project
        from basic_memory.schemas.search import SearchQuery
        from basic_memory.services.initialization import ProjectRepository, initialize_app

        self.config = ConfigManager().config
        if not self.config.database_path.resolve().is_relative_to(Path.cwd() / "config"):
            raise ValueError("expected a fresh local database")
        self.db, self.query, self.sync = db, SearchQuery, run_local_project_index_for_project
        await initialize_app(self.config)
        _, sm = await db.get_or_create_db(self.config.database_path)
        async with db.scoped_session(sm) as session:
            self.project, = await ProjectRepository().get_active_projects(session)
        if Path(self.project.path).resolve() != PROJECT:
            raise ValueError("unexpected Basic Memory project")
        # Equal SQLite scores use ingestion IDs as a tie break. Serial file
        # ingestion avoids letting task completion order choose those ranks.
        self.factory = LocalProjectIndexRuntimeFactory(read_max_concurrent=1, index_max_concurrent=1)
        self.service = (await self.factory.dependencies_for_project(self.project)).search_service
        return version("basic-memory")

    async def index(self):
        await self.sync(self.project, runtime_factory=self.factory, embeddings=False)

    def inspect(self):
        with sqlite3.connect(self.config.database_path.as_uri() + "?mode=ro", uri=True) as db:
            rows = db.execute("SELECT file_path,content_snippet FROM search_index WHERE type='entity'").fetchall()
        # Sync may stamp the input file with front matter. Compare the
        # searchable entity body to the original snapshot in the parent.
        return [[path, hashlib.sha256(body.strip().encode()).hexdigest()] for path, body in rows]

    async def search(self, query, k, budget):
        items = await self.service.search(self.query(text=query, retrieval_mode="fts"), limit=k)
        return {"hits": [clip(item.file_path, [item.content_snippet], budget) for item in items]}

    async def close(self):
        await self.db.shutdown_db()


def send(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


async def serve(adapter):
    send({"version": await adapter.open(), "runtime": "python " + sys.version.split()[0]})
    for line in sys.stdin:
        message = json.loads(line)
        op = message["op"]
        if op == "close":
            break
        try:
            if op == "search":
                send(await adapter.search(message["query"], message["k"], message["characters"]))
            elif op == "index":
                await adapter.index()
                send({"ok": True})
            elif op == "inspect":
                send({"indexed": adapter.inspect()})
            else:
                send({"failed": True})
        except Exception:
            send({"failed": True})
    await adapter.close()
    send({"closed": True})


def offline(event, args):
    if event == "socket.connect":
        raise PermissionError("benchmark has no network access")


if __name__ == "__main__":
    if not Path(".benchmark").is_file() or Path.home() != Path.cwd() / "home":
        raise SystemExit("Run through the benchmark client.")
    sys.addaudithook(offline)
    asyncio.run(serve({"second": Second, "basic": Basic}[sys.argv[1]]()))
