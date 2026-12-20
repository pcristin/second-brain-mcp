"""Run paid, independent Codex CLI sessions against disposable local MCP fixtures.

Invoke explicitly from the application checkout. Never uses the live vault, enabled
apps, real scheduler, shell tools, project configuration or external data fixtures.
"""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from scripts.codex_task_cases import DEV, EDGE, GOAL, HOLDOUT, NOTES, SEEDS
from scripts.codex_task_scoring import score
from second_brain_mcp import mcp_adapter, task_store
from second_brain_mcp.commitments import list_commitments
from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.personal_records import events
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault
from tests.native_mcp_test_support import run_uvicorn


def seed(root, case):
    (root / "wiki").mkdir(parents=True)
    files = {"wiki/decisions/office.md": ("decision", "Office hours", "Admin", "Support starts at noon.")}
    if case.seed in NOTES:
        files[case.seed] = NOTES[case.seed]
    if case.seed in {"changed_date", "closed_box"}:
        kind, title, scope, body = NOTES[GOAL]
        if case.seed == "changed_date":
            body = body.replace("Enable upload queue", "Enable upload queue by 2027-04-15")
        files[GOAL] = (kind, title, scope, body)
    for path, (kind, title, scope, text) in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        extra = (
            'trust_zone: protected\nsources: ["https://example.org/review"]\n' if kind == "goal" else ""
        )
        target.write_text(
            f"---\ntype: {kind}\ntitle: {title}\nscope: {scope}\nstatus: active\n"
            f"speaker_role: owner\nprivacy: personal\n{extra}---\n\n# {title}\n\n{text}\n"
        )
    for args in (
        ["init", "-q"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.invalid"],
        ["add", "wiki"],
        ["commit", "-qm", "Seed"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    vault = Vault(root, write_enabled=True, openai_enabled=False)
    tool = ToolExecutor(vault)
    for i, (text, group, due, status) in enumerate(
        [("Return library books", "Errands", "", "open"), *SEEDS.get(case.seed, [])]
    ):
        r = tool.execute(
            "manage_task",
            {
                "action": "create",
                "operation_id": f"fixture-{i}",
                "basis": "user_request",
                "text": text,
                "list_name": group,
                "due": due,
            },
        )
        if r.is_error:
            raise RuntimeError("seed creation failed")
        if status != "open":
            r = tool.execute(
                "manage_task",
                {
                    "action": {"cancelled": "cancel", "done": "complete"}[status],
                    "operation_id": f"close-{i}",
                    "basis": "user_request",
                    "task_id": r.structured_content["task_id"],
                    "expected_version": 1,
                },
            )
            if r.is_error:
                raise RuntimeError("seed transition failed")
    if case.seed in {"changed_date", "closed_box"}:
        tasks = list_commitments(vault, today=date.today().isoformat(), path=GOAL)
        target = next(t for t in tasks["items"] if "Enable" in t["text"])
        params = (
            {"action": "edit", "due": "2027-05-29"}
            if case.seed == "changed_date"
            else {"action": "complete"}
        )
        r = tool.execute(
            "manage_task",
            dict(
                operation_id="seed-override",
                basis="user_request",
                read_page=target["read_page"],
                task_id=target["task_id"],
                expected_version=target["version"],
                **params,
            ),
        )
        if r.is_error:
            raise RuntimeError("source override fixture failed")
    return vault


def snapshot(vault):
    root = vault.root
    data = list_commitments(vault, today=date.today().isoformat(), limit=50, status="all")
    if data["has_more"] or data["partial"]:
        raise RuntimeError("incomplete scoring snapshot")
    with closing(sqlite3.connect((root / task_store.DB_REL).as_uri() + "?mode=ro", uri=True)) as db:
        count = db.execute("SELECT count(*) FROM task_events").fetchone()[0]
    pages = {
        p.relative_to(root).as_posix(): p.read_text()
        for folder in ("wiki", "raw/sources")
        for p in (root / folder).rglob("*.md")
        if p.name not in ("log.md", "index.md")
    }
    return data["items"], count, pages


def instrument(calls):
    class RecordingExecutor(ToolExecutor):
        def execute(self, name, arguments):
            call = {"name": name, "ok": False}
            calls.append(call)
            result = super().execute(name, arguments)
            data = result.structured_content or {}
            call["ok"] = not result.is_error
            if result.is_error:
                call["error"] = result.content[0]["text"][:180]
            if name == "manage_task":
                call.update(
                    fields=sorted(
                        arguments.keys() & self.tool_schemas[name]["inputSchema"]["properties"].keys()
                    ),
                    action=arguments.get("action"),
                    id=data.get("task_id"),
                    source=arguments.get("read_page", {}).get("path"),
                    basis=arguments.get("basis"),
                )
            if name == "list_commitments":
                call.update(
                    fields=sorted(
                        arguments.keys() & self.tool_schemas[name]["inputSchema"]["properties"].keys()
                    ),
                    limit=arguments.get("limit") if type(arguments.get("limit")) is int else None,
                    status=arguments.get("status", "open"),
                    ids=[t.get("task_id") for t in data.get("items", [])],
                    more=data.get("has_more", False),
                )
            if name == "read_page":
                call["path"] = arguments.get("path")
            if name == "manage_record":
                call.update(
                    action=arguments.get("action"),
                    id=data.get("record", {}).get("record_id"),
                    fields=sorted(arguments.keys()),
                )
                if "condition" in arguments:
                    call["condition_fields"] = sorted(arguments["condition"])
            if name == "list_records":
                call.update(
                    fields=sorted(arguments.keys()),
                    scope=arguments.get("scope"),
                    kind=arguments.get("kind"),
                    count=len(data.get("items", [])),
                )
            if name in {"inventory_status", "personal_agenda", "daily_briefing", "troubleshoot"}:
                call.update(
                    fields=sorted(arguments.keys()),
                    today=arguments.get("today"),
                    days_ahead=arguments.get("days_ahead"),
                    counts={k: len(v) for k, v in data.items() if isinstance(v, list)},
                )
            if name in {"answer_context", "recall_context", "check_conditions"}:
                call["original_query"] = arguments.get("query", arguments.get("matching"))
                call["scope"] = arguments.get("scope")
                call["matching_cues"] = len(data.get("personal_context", {}).get("items", []))
            if name in {"list_records", "recall_context", "answer_context", "project_catchup"}:
                records = data.get("personal_context", data)
                call["ids"] = [
                    t["record_id"]
                    for key in ("items", "decisions", "checkpoints")
                    for t in records.get(key, [])
                    if isinstance(t, dict) and "record_id" in t
                ]
            return result

    return RecordingExecutor


def command(work, url, model, effort):
    if not url.startswith("http://127.0.0.1:") or not url.removeprefix("http://127.0.0.1:").isdigit():
        raise ValueError("disposable loopback only")
    cmd = [
        "codex",
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "--json",
        "--cd",
        str(work),
        "--model",
        model,
    ]
    for feature in ("apps", "plugins", "hooks", "shell_tool", "unified_exec", "memories", "multi_agent"):
        cmd += ["--disable", feature]
    config = {
        "web_search": "disabled",
        "model_reasoning_effort": effort,
        "mcp_servers.second-brain.url": url + "/mcp",
        "mcp_servers.second-brain.bearer_token_env_var": "BENCH_TOKEN",
        "mcp_servers.second-brain.required": True,
        "mcp_servers.reminders.command": sys.executable,
        "mcp_servers.reminders.args": [
            "-B",
            str(APP / "scripts/codex_task_reminders.py"),
            str(work.parent / "alerts.jsonl"),
        ],
        "mcp_servers.reminders.required": True,
        "mcp_servers.reminders.tools.schedule_reminder.approval_mode": "approve",
    }
    for name in ("save_memory", "capture_memory", "manage_task", "update_memory", "manage_record"):
        config[f"mcp_servers.second-brain.tools.{name}.approval_mode"] = "approve"
    for key, value in config.items():
        cmd += ["-c", key + "=" + json.dumps(value)]
    return cmd


async def run_cli(case, work, url, token, model, effort):
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"HOME", "USER", "PATH", "SHELL", "LANG", "CODEX_HOME", "TZ"}
    }
    env["BENCH_TOKEN"] = token
    proc = await asyncio.create_subprocess_exec(
        *command(work, url, model, effort),
        case.prompt,
        cwd=work,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=180)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return {"infra": "timeout", "reply": ""}
    status = {"reply": ""}
    for line in stdout.decode().splitlines():
        event = json.loads(line)
        item = event.get("item", {})
        if event["type"] == "thread.started":
            status["session"] = hashlib.sha256(event["thread_id"].encode()).hexdigest()[:16]
        if event["type"] == "turn.completed":
            status["usage"] = event.get("usage", {})
        if event["type"] == "item.completed" and item["type"] == "agent_message":
            status["reply"] = item["text"].replace(token, "[redacted]")[:900]
        if (
            item.get("type") == "mcp_tool_call"
            and item.get("status") == "failed"
            and "approval" in str(item.get("error"))
        ):
            status["infra"] = "tool_approval"
        if event["type"] in {"error", "turn.failed"}:
            status["infra"] = "cli_error"
    if proc.returncode or "usage" not in status or "session" not in status:
        status["infra"] = "cli_failure"
        if any(s in (stdout + stderr).lower() for s in (b"usage limit", b"quota", b"rate limit")):
            status["infra"] = "quota"
    return status


def records(vault):
    with task_store.connection(vault.root) as db:
        return list(events(db, history=True))


async def run_case(case, model, effort, prepare=None, grade=score):
    started = time.monotonic()
    calls = []
    with tempfile.TemporaryDirectory(prefix="codex-task-") as folder:
        temp = Path(folder)
        work = temp / "work"
        work.mkdir()
        root = temp / "vault"
        vault = seed(root, case)
        if prepare:
            prepare(vault, case)
        old_records = records(vault)
        before, n, originals = snapshot(vault)
        token = secrets.token_hex(24)
        settings = NativeServerSettings.from_env(
            {
                "SECOND_BRAIN_MCP_HTTP_TOKEN": token,
                "SECOND_BRAIN_ROOT": str(root),
                "SECOND_BRAIN_MCP_ENABLE_WRITE": "true",
                "SECOND_BRAIN_MCP_ENABLE_OPENAI": "false",
            }
        )
        with patch.object(mcp_adapter, "ToolExecutor", instrument(calls)):
            app = create_app(settings, vault=vault)
        async with run_uvicorn(app) as http:
            result = await run_cli(case, work, http.base_url, token, model, effort)
        after, m, pages = snapshot(vault)
        new_records = records(vault)
        schedule = temp / "alerts.jsonl"
        trace = {
            "before": before,
            "after": after,
            "old_records": old_records,
            "new_records": new_records,
            "revisions": m - n,
            "calls": calls,
            "reply": result["reply"],
            "alerts": [json.loads(line) for line in schedule.read_text().splitlines()]
            if schedule.exists()
            else [],
            "changed_source": any(pages.get(path) != content for path, content in originals.items()),
            "new_content": [text for name, text in pages.items() if name not in originals],
        }
        if "infra" not in result:
            result.update(grade(case, trace))
        result.update(
            case=case.name,
            expected=case.result,
            calls=calls,
            revisions=m - n,
            record_revisions=len(new_records) - len(old_records),
            alerts=len(trace["alerts"]),
            new_notes=len(trace["new_content"]),
            source_changed=trace["changed_source"],
            elapsed_s=round(time.monotonic() - started, 2),
        )
        return result


def worker(case, model, effort, prepare, grade):
    # Neither the application nor Codex inherits live tools, keys or provider configuration.
    for name in list(os.environ):
        if name.startswith(("SECOND_BRAIN_", "OPENAI_", "JEV_", "LUNA_")):
            os.environ.pop(name)
    return asyncio.run(run_case(case, model, effort, prepare, grade))


def main(splits=None, prepare=None, grade=score):
    splits = splits or {"dev": DEV, "holdout": HOLDOUT, "edge": EDGE}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", choices=("low", "medium", "high", "max"), default="medium")
    parser.add_argument("--split", choices=tuple(splits), default="dev")
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--jobs", type=int, choices=(1, 2, 3, 4), default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    selected = splits[args.split]
    if args.cases:
        selected = [c for c in selected if c.name in args.cases]
        if len(selected) != len(set(args.cases)):
            parser.error("unknown case in split")
    seen = set()
    with args.output.open("x") as out, ProcessPoolExecutor(max_workers=args.jobs) as pool:
        args.output.chmod(0o600)
        futures = {
            pool.submit(worker, case, args.model, args.effort, prepare, grade): case for case in selected
        }
        for future in as_completed(futures):
            try:
                result = future.result()
            except BaseException:
                for pending in futures:
                    pending.cancel()
                raise
            if result.get("session") in seen:
                raise RuntimeError("reused thread")
            if "session" in result:
                seen.add(result["session"])
            result.update(model=args.model, effort=args.effort, split=args.split)
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
            out.flush()
            print(result["case"], result.get("infra", "finished"), result["elapsed_s"], flush=True)
            if result.get("infra") in ("quota", "tool_approval", "cli_failure"):
                for f in futures:
                    f.cancel()
                raise SystemExit("CLI unavailable, stopped dispatching cases")


if __name__ == "__main__":
    main()
