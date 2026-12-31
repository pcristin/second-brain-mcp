#!/usr/bin/env python3
"""Print a bounded support report from existing vault files."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Argparse normally echoes invalid arguments and the executable path.
        raise ValueError("invalid_arguments")


def failure(code, step):
    return {"schema_version": 1, "status": "error", "reasons": [code], "next_steps": [step]}


def render(data, as_json):
    if as_json:
        return json.dumps(data, ensure_ascii=True, sort_keys=True)
    lines = [f"Setup and indexing - {data['status']}"]
    if "versions" in data:
        lines.extend([
            "  ".join(f"{name} {version}" for name, version in data["versions"].items()),
            f"{data['transport']}  {data['access']}  provider {data['provider']}  index {data['index']}",
            "  ".join(f"{name} {value}" for name, value in data["counts"].items() if value is not None),
        ])
    lines.extend(f"{code} - {step}" for code, step in zip(data["reasons"], data["next_steps"]))
    return "\n".join(filter(None, lines))


def main(argv):
    parser = Parser(prog="diagnose", description=__doc__, allow_abbrev=False)
    parser.add_argument("--vault", required=True)
    parser.add_argument("--transport", required=True, choices=("stdio", "http"))
    parser.add_argument("--write", action="store_true", help="Report a stdio launcher configured with --write")
    parser.add_argument("--json", action="store_true", help="Print the same fields as JSON")
    try:
        args = parser.parse_args(argv)
        if not args.vault.strip() or (args.write and args.transport != "stdio"):
            parser.error("invalid combination")
    except ValueError:
        print(render(failure("invalid_arguments", "Check the options with --help."), "--json" in argv))
        return 2
    try:
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            from second_brain_mcp.diagnostics import report
            data = report(Path(args.vault), transport=args.transport, write=args.write)
            output = render(data, args.json)
    except (OSError, ValueError):
        data = failure("vault_unavailable", "Check the selected vault and read permissions locally.")
    except Exception:
        data = failure("diagnostics_unavailable", "Check the locked installation and retry locally.")
    else:
        print(output)
        return 0
    print(render(data, args.json))
    return 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main(sys.argv[1:]))
