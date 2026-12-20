"""Local-only owner approval and revocation. Never serves an HTTP endpoint."""

import argparse
import os
from .runtime_config import https_origin
import json
from pathlib import Path
import time

from .personal_oauth import PersonalOAuthProvider
from .oauth_store import GrantEvent, record_grant_event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("command", choices=[
        "status", "pending", "approve", "open-enrollment", "close-enrollment", "revoke-all",
    ])
    parser.add_argument("request_id", nargs="?")
    args = parser.parse_args()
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
            provider.approve(args.request_id)
        except ValueError as exc:
            parser.error(str(exc))
        print("Connection approved")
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
