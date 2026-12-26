"""Local-only owner approval and revocation. Never serves an HTTP endpoint."""

import argparse
import os
from .runtime_config import https_origin, vault_root
import json
from pathlib import Path
import time

from .personal_oauth import PersonalOAuthProvider, allowed_redirect
from .oauth_store import GrantEvent, record_grant_event
from .project_catalog import load_project_catalog, resolve_project_identity


def project_selector(args):
    """Prepare owner-side settings before taking the OAuth transaction lock."""
    if args.no_project:
        return None
    defaults = {}
    if args.project is None:
        path = args.state.with_name(args.state.name + ".projects.json")
        try:
            contents = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError):
            raise ValueError("Cannot read the private project defaults") from None
        try:
            defaults = json.loads(contents)
            if not isinstance(defaults, dict) or any(
                    not allowed_redirect(url) or not isinstance(value, str) or not value.strip()
                    for url, value in defaults.items()):
                raise ValueError
        except ValueError:
            raise ValueError("Invalid private project defaults") from None
    catalog = load_project_catalog(args.vault or vault_root())

    def select(callback):
        identity = args.project if args.project is not None else defaults.get(callback)
        if identity is None:
            return None
        project = resolve_project_identity(identity, catalog)["project"]
        if not project or (args.project is None and project["project_id"] != identity):
            raise ValueError("Select one registered project in the serving vault. Use its ID for defaults.")
        return project["project_id"]

    return select


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("command", choices=[
        "status", "pending", "approve", "open-enrollment", "close-enrollment", "revoke-all",
    ])
    parser.add_argument("request_id", nargs="?")
    parser.add_argument("--vault", type=Path, help="Serving vault for project resolution (default SECOND_BRAIN_ROOT)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--project", help="Default reads and restrict writes to this registered project (name, alias, definition path or ID)")
    group.add_argument("--no-project", action="store_true", help="Approve without a project filter or project write restriction")
    args = parser.parse_args()
    if args.command != "approve" and (args.project is not None or args.no_project):
        parser.error("Project selection applies only to approve")
    if not args.state.is_file():
        parser.error("OAuth state does not exist; start the OAuth-enabled service first")
    try:
        origin = https_origin(os.environ.get("SECOND_BRAIN_MCP_PUBLIC_URL", ""))
    except ValueError:
        parser.error("Set SECOND_BRAIN_MCP_PUBLIC_URL to the service HTTPS origin")
    provider = PersonalOAuthProvider(args.state, origin + "/mcp")
    if args.command == "status":
        print(json.dumps(provider.store.status(), indent=2))
    elif args.command == "approve":
        if not args.request_id:
            parser.error("approve requires the request ID displayed in your browser")
        try:
            project_id = provider.approve(args.request_id, select_project=project_selector(args))
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Connection approved with default project {project_id} and project-scoped writes"
              if project_id else "Connection approved without a project write restriction")
    elif args.command == "pending":
        with provider.store.transaction() as db:
            rows = db.execute("SELECT payload FROM records WHERE kind='pending' AND expires>?",
                              (time.time(),)).fetchall()
        for row in rows:
            record = json.loads(row[0])
            print(json.dumps({"id": record["id"], "status": record["status"],
                              "client_id": record["client_id"],
                              "redirect_uri": record["params"]["redirect_uri"],
                              "scopes": record["params"]["scopes"]}))
    elif args.command == "open-enrollment":
        provider.open_enrollment()
        print("OAuth enrollment opened for 10 minutes; approval closes it automatically")
    elif args.command == "close-enrollment":
        provider.close_enrollment()
        print("OAuth enrollment closed; existing tokens remain valid")
    elif args.command == "revoke-all":
        with provider.store.transaction() as db:
            db.execute("UPDATE enrollment SET open_until=0 WHERE id=1")
            db.execute("DELETE FROM records WHERE kind IN ('pending', 'code', 'access', 'refresh', 'spent_refresh')")
            record_grant_event(db, GrantEvent.OWNER_REVOKED_ALL)
        print("All OAuth links and pending grants revoked; static bearer clients are unaffected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
