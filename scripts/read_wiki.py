#!/usr/bin/env python3
"""Find or verify a wiki citation locally, without starting the MCP server."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.wiki_reader import WikiReader


def _plain(text):
    # Note text is untrusted, including terminal control sequences.
    return "".join(c for c in text if c.isprintable() or c in "\n\t")


def _show(reference):
    print(_plain(reference["title"]).replace("\n", " "))
    print(f'  {reference["path"]}')
    print(f'  SHA-256  {reference["content_sha256"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--vault", type=Path, required=True, help="Real path to an existing vault")
    parser.add_argument("--scope", default="global", help="One exact scope (default global)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--search", default="", help="Match title or body text, or omit to list pages")
    action.add_argument("--open", metavar="PATH", help="Exact wiki path from a citation or result")
    parser.add_argument("--sha256", help="Expected content_sha256 for --open")
    args = parser.parse_args()
    if (args.open is None) != (args.sha256 is None):
        parser.error("Use --open PATH and --sha256 DIGEST together.")
    try:
        reader = WikiReader(args.vault.expanduser(), scope=args.scope)
        if args.open is None:
            results = reader.search(args.search)
            print(f'Matching pages  {results["total"]}')
            for item in results["items"]:
                _show(item)
        else:
            page = reader.open_page(args.open, expected_content_sha256=args.sha256)
            _show(page)
            print()
            print(_plain(page["content"]).strip())
            for key, label in (("links", "Links"), ("backlinks", "Linked from")):
                if page[key]:
                    print(f"\n{label}")
                    for link in page[key]:
                        _show(link)
    except ValueError as exc:
        message = {
            "source_changed": "The page changed. Search again and check the new digest.",
            "invalid_expected_content_sha256": "Use the 64 lowercase hex digits from the citation.",
            "invalid_scope": "Choose a nonempty scope.",
            "wiki_unavailable": "Cannot read the wiki. Check the vault path and permissions.",
        }.get(str(exc), "Page unavailable in this scope.")
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
