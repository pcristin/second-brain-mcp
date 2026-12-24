#!/usr/bin/env python3
"""Read one verified citation or browse selected wiki scopes."""
import argparse
from contextlib import ExitStack
import hashlib
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.setup_agent import DECISION, TITLE
from second_brain_mcp.viewer_index import ViewerIndex
from second_brain_mcp.wiki_reader import WikiReader
from second_brain_mcp.wiki_viewer import HostedViewerServer, ViewerServer


def demo(root):
    path = "wiki/decisions/2026-04-18-moon-garden-markers.md"
    page = root / path
    page.parent.mkdir(parents=True)
    body = f"""---
title: {TITLE}
type: decision
status: active
created: 2026-04-18
privacy: personal
scope: global
---
# {TITLE}

> {DECISION}

## Why triangles?

The moonflowers open at dusk. By the time the evening crew reaches the
far beds, the blue and green labels look alike. A volunteer can feel the
three corners of a triangle through a gardening glove, even with the
path lights off.

## Placement

- Set one **triangular marker** at the start of each moonflower row.
- Keep the round markers for the night phlox.
"""
    data = body.encode("utf-8")
    page.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="Try a disposable Moon Garden decision")
    source.add_argument("--vault", type=Path, help="Real path to an existing vault")
    parser.add_argument("--open", metavar="PATH", help="Exact wiki path from a citation")
    parser.add_argument("--sha256", help="Expected content_sha256 from the citation")
    parser.add_argument("--browse", action="store_true", help="Allow search and navigation in selected scopes")
    parser.add_argument("--scope", action="append", help="Exact scope (default global), repeat with --browse")
    hosted = parser.add_argument_group("HTTPS proxy", "Provide all three options for a hosted viewer.")
    hosted.add_argument("--https-origin", help="Exact public HTTPS origin, without /viewer/")
    hosted.add_argument("--socket", type=Path, help="Private Unix socket for the HTTPS proxy")
    hosted.add_argument("--key-file", type=Path, help="Owner-only file containing the viewer key")
    args = parser.parse_args()
    remote = (args.https_origin, args.socket, args.key_file)
    if any(arg is not None for arg in remote) and not all(remote):
        parser.error("Use --https-origin, --socket and --key-file together.")
    if args.demo and any(arg is not None for arg in (args.open, args.sha256, args.scope)):
        parser.error("Use --demo on its own.")
    if args.browse and (args.open is not None or args.sha256 is not None):
        parser.error("Choose --browse or a single citation with --open and --sha256.")
    if not args.browse and len(args.scope or []) > 1:
        parser.error("Multiple scopes require --browse.")
    if args.vault and not args.browse and not (args.open and args.sha256):
        parser.error("Use --vault with --open PATH and --sha256 DIGEST.")
    if not args.https_origin and not sys.stderr.isatty():
        parser.error("Run in a private terminal to receive the access code.")

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with ExitStack() as stack:
            if args.demo:
                root = Path(stack.enter_context(TemporaryDirectory(prefix="moon-garden-")))
                path, digest = demo(root)
            else:
                root = args.vault.expanduser()
                path, digest = args.open, args.sha256
            scopes = tuple(args.scope or ["global"])
            if args.browse:
                if args.demo:
                    from scripts.viewer_demo import populate
                    populate(root)
                    scopes = ("global", "garden")
                reader = ViewerIndex(root, scopes)
                reader.search()
                path = digest = None
            else:
                reader = WikiReader(root, scope=scopes[0])
                reader.open_page(path, expected_content_sha256=digest)
            if args.https_origin:
                server = stack.enter_context(HostedViewerServer(
                    reader, path, digest, origin=args.https_origin,
                    socket_path=args.socket, key_file=args.key_file))
                server.serve_forever()
                return 0
            server = stack.enter_context(ViewerServer(reader, path, digest))
            print(f"Open {server.origin}/ in your browser.\nAccess code: {server.code}\n"
                  "Expires in 10 minutes. Press Ctrl+C to stop.", file=sys.stderr, flush=True)
            server.timeout = 0.25
            while not server.expired:
                server.handle_request()
    except KeyboardInterrupt:
        pass
    except ValueError as exc:
        error = "Cannot verify the citation. Check the vault, scope, path and digest."
        if args.browse:
            error = "Cannot start browsing. Check the wiki and selected scopes."
        if str(exc) == "source_changed":
            error = "The page changed. Check the new digest."
        elif args.https_origin:
            error += " Also check the HTTPS origin, socket directory and viewer key."
        print(error, file=sys.stderr)
        return 1
    except OSError:
        print("Cannot start the viewer. Check file and socket permissions.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
