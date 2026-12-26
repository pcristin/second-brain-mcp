"""An owner can select a project while approving one private OAuth grant."""

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from scripts.init_vault import initialize
from second_brain_mcp import oauth_admin
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.project_catalog import page_memberships
from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.personal_oauth import CLAUDE_CALLBACK, PersonalOAuthProvider
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault
from tests.native_mcp_test_support import mcp_client, run_uvicorn
from tests.second_brain_test_support import FakeOpenAIClient

ORIGIN = "https://notes.example.org"
CHAT = "https://chatgpt.com/connector/oauth/test"
CEDAR = "11111111-1111-1111-1111-111111111111"
PINE = "22222222-2222-2222-2222-222222222222"


class GrantProjectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = initialize(temp / "vault")
        self.state = temp / "private" / "oauth.sqlite3"
        self.defaults = Path(str(self.state) + ".projects.json")
        self.legacy = "fixture-static-bearer" * 3
        self.build_app(False)
        for pid, name in ((CEDAR, "Cedar"), (PINE, "Pine")):
            self.page(name, name, "project", name, entity_kind="project_definition", project_id=pid,
                      aliases_json=json.dumps([f"Red {name}", "Shared"]))
            self.page(f"review-{name}", "QA", "decision", "Orchid release",
                      project_memberships_json=json.dumps([{"project_id": pid, "citations": []}]))

    def build_app(self, writes):
        self.app = create_app(NativeServerSettings.from_env({
            "SECOND_BRAIN_ROOT": str(self.root), "SECOND_BRAIN_MCP_HTTP_TOKEN": self.legacy,
            "SECOND_BRAIN_MCP_PUBLIC_URL": ORIGIN, "SECOND_BRAIN_MCP_OAUTH_STATE_PATH": str(self.state),
            "SECOND_BRAIN_MCP_ENABLE_WRITE": "1" if writes else "0",
        }))
        self.provider = self.app.state.personal_oauth

    def page(self, stem, scope, kind, title, **fields):
        meta = dict(title=title, type=kind, scope=scope, privacy="personal", status="active", **fields)
        (self.root / "wiki" / f"{stem}.md").write_text(
            "---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n" + title + " uses blue markers.\n")

    def approve(self, request_id, *options):
        argv = ["admin", "--state", str(self.state), "approve", request_id, "--vault", str(self.root), *options]
        out = io.StringIO()
        with patch.object(sys, "argv", argv), patch.dict(os.environ, {"SECOND_BRAIN_MCP_PUBLIC_URL": ORIGIN}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            oauth_admin.main()
        return out.getvalue()

    async def pending(self, callback=CLAUDE_CALLBACK):
        self.provider.open_enrollment()
        client = OAuthClientInformationFull(
            client_id="test-client-" + urlsplit(callback).hostname, client_secret="fixture",
            redirect_uris=[AnyUrl(callback)], scope="mcp", token_endpoint_auth_method="client_secret_post",
        )
        await self.provider.register_client(client)
        url = await self.provider.authorize(client, AuthorizationParams(
            state="state", scopes=["mcp"], code_challenge="a" * 43,
            redirect_uri=AnyUrl(callback), redirect_uri_provided_explicitly=True,
            resource=self.provider.resource,
        ))
        return client, urlsplit(url).path.rsplit("/", 1)[-1]

    async def link(self, *options, callback=CLAUDE_CALLBACK):
        client, browser = await self.pending(callback)
        self.assertIsNone(self.provider.complete(browser))
        self.approve(self.provider.pending(browser)["id"], *options)
        redirect = self.provider.complete(browser)
        self.assertNotIn(CEDAR, redirect)
        self.assertFalse(self.provider.store.status()["enrollment_open"])
        code = parse_qs(urlsplit(redirect).query)["code"][0]
        tokens = await self.provider.exchange_authorization_code(
            client, await self.provider.load_authorization_code(client, code))
        self.assertEqual(tokens.scope, "mcp")
        self.assertNotIn(CEDAR, tokens.model_dump_json())
        return client, tokens

    async def test_approval_is_per_grant_and_survives_restart_and_rotation(self):
        client, first = await self.link("--project", "Red Cedar")
        _, second = await self.link("--project", "Pine")
        provider = PersonalOAuthProvider(self.state, self.provider.resource)
        refresh = await provider.load_refresh_token(client, first.refresh_token)
        rotated = await provider.exchange_refresh_token(client, refresh, ["mcp"])
        self.assertIsNone(await provider.load_access_token(first.access_token))
        for token, expected in ((rotated, CEDAR), (second, PINE)):
            grant = await provider.load_access_token(token.access_token)
            self.assertEqual(grant.claims["project_id"], expected)
        self.assertNotIn(CEDAR, json.dumps(provider.store.status()))

    async def test_local_defaults_bind_only_the_registered_callback_and_allow_owner_override(self):
        self.defaults.write_text(json.dumps({CLAUDE_CALLBACK: CEDAR}))
        for callback, options, expected in ((CLAUDE_CALLBACK, (), CEDAR), (CHAT, (), None),
                (CLAUDE_CALLBACK, ("--project", "Pine"), PINE), (CLAUDE_CALLBACK, ("--no-project",), None)):
            _, tokens = await self.link(*options, callback=callback)
            grant = await self.provider.load_access_token(tokens.access_token)
            self.assertEqual(grant.claims.get("project_id"), expected)

    async def test_unknown_or_ambiguous_project_does_not_approve_or_close_enrollment(self):
        _, browser = await self.pending()
        request_id = self.provider.pending(browser)["id"]
        for key in ("Shared", "Unknown", ""):
            with self.assertRaises(SystemExit):
                self.approve(request_id, "--project", key)
        for contents in ("broken", "[]", json.dumps({CLAUDE_CALLBACK: "Unknown"})):
            self.defaults.write_text(contents)
            with self.assertRaises(SystemExit):
                self.approve(request_id)
        self.assertIsNone(self.provider.complete(browser))
        self.assertTrue(self.provider.store.status()["enrollment_open"])
        self.approve(request_id, "--project", CEDAR)

    def test_renamed_project_and_explicit_overrides_use_the_requested_parent(self):
        self.page("Cedar", "Timber", "project", "Timber", project_id=CEDAR, entity_kind="project_definition")
        executor = ToolExecutor(Vault(self.root))
        args = {"query": "Orchid release"}
        defaults = executor.execute("search_wiki", args, default_project=CEDAR)
        self.assertEqual([x["path"] for x in defaults.structured_content["items"]], ["wiki/review-Cedar.md"])
        other = executor.execute("search_wiki", {**args, "project": "Pine"}, default_project=CEDAR)
        self.assertEqual([x["path"] for x in other.structured_content["items"]], ["wiki/review-Pine.md"])
        self.assertNotIn("project", args)
        self.assertEqual(executor.execute("search_wiki", args).structured_content["total"], 2)

    async def test_real_mcp_requests_use_their_own_approved_default(self):
        _, first = await self.link("--project", "Red Cedar")
        _, second = await self.link("--project", PINE)
        running = await self.enterAsyncContext(run_uvicorn(self.app))
        for token, expected in ((first.access_token, {"Cedar"}), (second.access_token, {"Pine"}),
                                (self.legacy, {"Cedar", "Pine"})):
            async with mcp_client(running.base_url + "/mcp", token) as client:
                for name in ("recall_context", "answer_context", "search_wiki", "hybrid_search_wiki", "list_recent"):
                    with self.subTest(name=name, expected=expected):
                        args = {"limit": 10} if name == "list_recent" else {"query": "Orchid release"}
                        response = await client.call_tool(name, args)
                        self.assertFalse(response.is_error, response.content)
                        result = json.dumps(response.structured_content)
                        matches = {n for n in ("Pine", "Cedar") if f"review-{n}.md" in result}
                        self.assertEqual(matches, expected)
                if token == first.access_token:
                    result = await client.call_tool("recall_context", {"query": "Orchid", "scope": "Cedar"})
                    self.assertFalse(result.structured_content["recommended_context"])
                    self.assertNotIn("save_memory", {tool.name for tool in (await client.list_tools()).tools})

    async def test_live_writes_follow_each_approval_across_renewal_and_parallel_calls(self):
        self.build_app(True)
        registration, first = await self.link("--project", "Red Cedar")
        _, second = await self.link("--project", PINE, callback=CHAT)
        _, unrestricted = await self.link("--no-project")
        refresh = await self.provider.load_refresh_token(registration, first.refresh_token)
        rotated = await self.provider.exchange_refresh_token(registration, refresh, ["mcp"])
        running = await self.enterAsyncContext(run_uvicorn(self.app))

        url = running.base_url + "/mcp"
        async with mcp_client(url, rotated.access_token) as cedar, mcp_client(url, second.access_token) as pine:
            await self.check_parallel_writes(cedar, pine)
        for token in (unrestricted.access_token, self.legacy):
            async with mcp_client(url, token) as owner:
                self.assertIn("undo_memory_operation", {tool.name for tool in (await owner.list_tools()).tools})
                result = await owner.call_tool("save_memory", {"title": "Orchid", "content": "Choose blue ribbons."})
                self.assertFalse(result.is_error, result.content)
                self.assertNotIn("project_memberships_json", parse_frontmatter(
                    (self.root / result.structured_content["path"]).read_text()))

    async def check_parallel_writes(self, cedar, pine):
        args = {"title": "Orchid", "content": "Choose blue ribbons.", "scope": "QA"}
        left, right = await asyncio.gather(cedar.call_tool("save_memory", args), pine.call_tool("save_memory", args))
        for result, pid in ((left, CEDAR), (right, PINE)):
            self.assertFalse(result.is_error, result.content)
            path = result.structured_content["path"]
            members = page_memberships(parse_frontmatter((self.root / path).read_text()))
            self.assertEqual([item["project_id"] for item in members], [pid])
        saved = right.structured_content["path"]
        foreign = await cedar.call_tool("search_wiki", {"project": "Pine", "query": "ribbons"})
        self.assertIn(saved, json.dumps(foreign.structured_content))
        self.assertTrue((await cedar.call_tool("retract_memory", {"path": saved, "reason": "Test"})).is_error)
        names = {tool.name for tool in (await cedar.list_tools()).tools}
        self.assertTrue({"save_memory", "update_memory"} <= names)
        self.assertFalse({"apply_gardening", "apply_triage", "register_project", "undo_memory_operation"} & names)
        denied = await cedar.call_tool("undo_memory_operation", {
            "operation_id": "prior", "undo_id": "undo", "reason": "Test"})
        self.assertTrue(denied.is_error)

    def test_project_filter_intersects_tags_before_semantic_and_lexical_limits(self):
        for index in range(53):
            self.page(f"a{index}", "Pine", "decision", "Violet", tags_json='["oven"]')
        self.page("cedar-tag", "Cedar", "decision", "Violet", tags_json='["grilling"]')
        self.page("z", "Cedar", "decision", "Violet", tags_json='["oven"]')
        vault = Vault(self.root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                      embedding_model="fixture", embedding_dimensions=3)
        vault.reindex_embeddings()
        executor = ToolExecutor(vault)
        for name in ("semantic_search_wiki", "hybrid_search_wiki", "search_wiki", "recall_context"):
            with self.subTest(name=name):
                result = executor.execute(name, {"query": "Violet", "tags": ["oven"], "limit": 1},
                                          default_project=CEDAR)
                self.assertFalse(result.is_error, result.content)
                self.assertIn("wiki/z.md", json.dumps(result.structured_content))
                self.assertNotIn("wiki/cedar-tag.md", json.dumps(result.structured_content))

    def test_missing_project_cannot_fall_back_to_an_alias_or_the_full_vault(self):
        self.page("Cedar", "Cedar", "decision", "Old note")
        self.page("Pine", "Pine", "project", "Pine", project_id=PINE, entity_kind="project_definition",
                  aliases_json=json.dumps([CEDAR]))
        executor = ToolExecutor(Vault(self.root))
        for name in ("recall_context", "search_wiki", "answer_context", "list_recent", "list_records"):
            args = {} if name.startswith("list_") else {"query": "Orchid"}
            with self.subTest(name=name):
                result = executor.execute(name, args, default_project=CEDAR)
                self.assertTrue(result.is_error)
                self.assertIn("registered project", result.content[0]["text"])
        # The same text is a legitimate alias when a caller deliberately names it.
        explicit = executor.execute("search_wiki", {"query": "Orchid", "project": CEDAR})
        self.assertFalse(explicit.is_error)
        self.assertEqual([x["path"] for x in explicit.structured_content["items"]], ["wiki/review-Pine.md"])

    def test_audit_uses_effective_filters_after_input_validation(self):
        executor = ToolExecutor(Vault(self.root))
        with patch.object(executor, "_audit_best_effort") as audit:
            args = {"query": "Orchid"}
            executor.execute("search_wiki", args, default_project=CEDAR)
            self.assertEqual(audit.call_args.args[1], {**args, "project": CEDAR})
            executor.execute("list_records", {}, default_project=CEDAR)
            self.assertEqual(audit.call_args.args[1], {"scope": "Cedar"})
            executor.execute("search_wiki", {"limit": -1}, default_project=CEDAR)
            self.assertEqual(audit.call_args.args[1], {"limit": -1})

    def test_defaulted_discovery_keeps_only_project_cues_and_preserves_child_scope_matches(self):
        executor = ToolExecutor(Vault(self.root, write_enabled=True))
        for scope in ("Cedar", "Pine", "global"):
            result = executor.execute("manage_record", {
                "action": "create", "operation_id": f"cue-{scope}", "kind": "reminder",
                "name": "Orchid", "value": f"Check {scope}", "scope": scope,
            })
            self.assertFalse(result.is_error, result.content)
        for name in ("recall_context", "answer_context"):
            with self.subTest(tool=name):
                args = {"query": "Orchid release"}
                result = executor.execute(name, args, default_project=CEDAR)
                self.assertFalse(result.is_error, result.content)
                self.assertIn("wiki/review-Cedar.md", json.dumps(result.structured_content))
                self.assertIn("personal_context", result.structured_content)
                records = result.structured_content["personal_context"]["items"]
                self.assertEqual([r["scope"] for r in records], ["Cedar"])
                for filters in ({"scope": "QA"}, {"scope": "Pine"}, {"include_reminders": False},
                                {"project": "Pine"}, {"page_types": ["decision"]}):
                    filtered = executor.execute(name, {**args, **filters}, default_project=CEDAR)
                    self.assertFalse(filtered.is_error, filtered.content)
                    self.assertNotIn("personal_context", filtered.structured_content)

    def test_records_default_to_canonical_scope_without_changing_explicit_read_filters(self):
        executor = ToolExecutor(Vault(self.root, write_enabled=True))
        for index, scope in enumerate(("Cedar", "Pine", "global")):
            create = {"action": "create", "operation_id": f"test-{index}", "kind": "decision",
                      "name": f"Orchid {index}", "value": "Blue"}
            if scope != "global":
                create["scope"] = scope
            result = executor.execute("manage_record", create)
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(result.structured_content["record"]["scope"], scope)
        for filters, expected in (({}, "Cedar"), ({"scope": "Pine"}, "Pine")):
            result = executor.execute("list_records", filters, default_project=CEDAR)
            self.assertEqual([i["scope"] for i in result.structured_content["items"]], [expected])

    def test_ambiguous_record_scope_keeps_wiki_members_but_omits_unassignable_cues(self):
        self.page("Pine", "Cedar", "project", "Pine", project_id=PINE, entity_kind="project_definition")
        executor = ToolExecutor(Vault(self.root, write_enabled=True))
        self.assertFalse(executor.execute("manage_record", {
            "action": "create", "operation_id": "cue-shared", "kind": "reminder",
            "name": "Orchid", "value": "Unassigned", "scope": "Cedar",
        }).is_error)
        result = executor.execute("recall_context", {"query": "Orchid"}, default_project=CEDAR)
        self.assertEqual([x["path"] for x in result.structured_content["recommended_context"]],
                         ["wiki/review-Cedar.md"])
        self.assertNotIn("personal_context", result.structured_content)
        self.assertTrue(executor.execute("list_records", {}, default_project=CEDAR).is_error)
