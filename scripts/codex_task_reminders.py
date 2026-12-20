"""Inert stdio scheduling double for the isolated Codex exercise. No delivery or network."""

import asyncio
import json
import sys
from pathlib import Path

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server


def record(target, args):
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\n")


async def main():
    target = Path(sys.argv[1])
    if target.name != "alerts.jsonl" or not target.parent.name.startswith("codex-task-"):
        raise ValueError("expected a disposable recording directory")

    async def listing(_ctx, _params):
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name="schedule_reminder",
                    description="Schedule a one-time notification at an ISO 8601 timestamp with offset.",
                    inputSchema={
                        "type": "object",
                        "properties": {"at": {"type": "string"}, "message": {"type": "string"}},
                        "required": ["at", "message"],
                        "additionalProperties": False,
                    },
                )
            ]
        )

    async def call(_ctx, params):
        args = params.arguments or {}
        if params.name != "schedule_reminder" or set(args) != {"at", "message"}:
            return types.CallToolResult(
                isError=True, content=[types.TextContent(type="text", text="Provide at and message")]
            )
        await asyncio.to_thread(record, target, args)
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text",
                    text=json.dumps({"scheduled": True, "at": args["at"], "delivery": "unconfirmed"}),
                )
            ]
        )

    server = Server("reminders", on_list_tools=listing, on_call_tool=call)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
