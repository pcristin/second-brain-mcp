#!/usr/bin/env python3
"""Fail when a tracked source or test file exceeds the project line limit."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


SOURCE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".go",
    ".h",
    ".hpp",
    ".java",
    ".js",
    ".jsx",
    ".py",
    ".rs",
    ".sh",
    ".ts",
    ".tsx",
}
EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "generated",
    "node_modules",
    "vendor",
    "vendored",
}


def tracked_source_files(root: Path) -> list[Path]:
    manifest = root / ".release-tracked-files.json"
    if manifest.is_file():
        raw_paths = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(raw_paths, list) or not all(
            isinstance(item, str) for item in raw_paths
        ):
            raise ValueError(
                "release tracked-file manifest must be a list of paths"
            )
        paths = [Path(item) for item in raw_paths]
    else:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        paths = [
            Path(item.decode("utf-8"))
            for item in result.stdout.split(b"\0")
            if item
        ]
    return [
        path
        for path in paths
        if path.suffix.casefold() in SOURCE_SUFFIXES
        and not EXCLUDED_PARTS.intersection(path.parts)
    ]


def oversized_sources(root: Path, limit: int = 500) -> list[tuple[Path, int]]:
    oversized = []
    for relative in tracked_source_files(root):
        path = root / relative
        if not path.is_file():
            continue
        lines = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        if lines > limit:
            oversized.append((relative, lines))
    return sorted(oversized, key=lambda item: (-item[1], item[0].as_posix()))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    failures = oversized_sources(args.root.resolve(), args.limit)
    if not failures:
        print(f"source-size gate passed: every tracked source/test file is <= {args.limit} lines")
        return 0
    for path, lines in failures:
        print(f"{lines:5} {path}")
    print(f"source-size gate failed: {len(failures)} file(s) exceed {args.limit} lines")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
