#!/usr/bin/env python3
"""Drain queued Second Brain embedding jobs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root

from second_brain_mcp.server import Vault


def load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key, value.strip().strip("\"'"))


def drain_queue(root: Path, *, max_jobs: int = 1, openai_client: Any | None = None) -> dict[str, Any]:
    vault = Vault(root, openai_enabled=True, openai_client=openai_client)
    return vault.drain_embedding_queue(max_jobs=max_jobs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Drain queued Second Brain embedding jobs.")
    parser.add_argument("--root", type=Path, default=vault_root())
    parser.add_argument("--env-file", type=Path, default=env_file())
    parser.add_argument("--max-jobs", type=int, default=1)
    args = parser.parse_args(argv)

    load_env_file(args.env_file)
    result = drain_queue(args.root, max_jobs=args.max_jobs)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if all(job.get("status") == "retry_wait" or (job.get("status") in {"done", "queued"} and not job.get("error")) for job in result.get("jobs", [])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
