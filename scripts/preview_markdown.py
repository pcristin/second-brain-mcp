#!/usr/bin/env python3
"""Estimate a Markdown import locally, without writing files or opening a destination."""

import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.markdown_preview import PreviewLimit, preview_folder


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # The default error can echo a private path or argument.
        raise ValueError


def main(argv):
    parser = Parser(prog="preview_markdown", description=__doc__, allow_abbrev=False)
    parser.add_argument("--folder", required=True, help="Local folder to scan read-only")
    parser.add_argument("--details", action="store_true", help="Include private relative paths and titles")
    try:
        args = parser.parse_args(argv)
        if not args.folder.strip():
            raise ValueError
    except ValueError:
        print(json.dumps({"error": "invalid_arguments"}))
        return 2
    try:
        result = preview_folder(Path(args.folder), details=args.details)
    except PreviewLimit:
        print(json.dumps({"error": "preview_limit"}))
        return 1
    except (ValueError, OSError):
        print(json.dumps({"error": "folder_unavailable"}))
        return 1
    except Exception:
        print(json.dumps({"error": "preview_failed"}))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
