import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.tool_catalog import tool_definitions
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class P1McpToolTests(unittest.TestCase):
    def test_catalog_exposes_read_tools_and_gates_mutations(self):
        readonly = {tool["name"] for tool in tool_definitions()}
        writable = {
            tool["name"]
            for tool in tool_definitions(write_enabled=True)
        }

        self.assertTrue(
            {
                "search_sources",
                "query_memory_graph",
                "memory_lifecycle_status",
            }.issubset(readonly)
        )
        self.assertFalse("forget_memory" in readonly)
        self.assertTrue(
            {
                "consolidate_memories",
                "retract_memory",
                "restore_memory",
                "forget_memory",
            }.issubset(writable)
        )

    def test_capture_and_save_schemas_accept_claim_provenance(self):
        tools = {
            tool["name"]: tool
            for tool in tool_definitions(
                write_enabled=True,
                openai_enabled=True,
            )
        }
        for name in ("capture_memory", "save_memory"):
            properties = tools[name]["inputSchema"]["properties"]
            self.assertIn("speaker", properties)
            self.assertIn("scope", properties)
            self.assertIn("valid_from", properties)
            self.assertIn("trust_zone", properties)
            self.assertIn("retention", properties)

    def test_dispatch_queries_graph_and_explicit_sources(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "wiki" / "people").mkdir(parents=True)
        (root / "raw" / "sources").mkdir(parents=True)
        (root / "wiki" / "people" / "alex.md").write_text(
            "---\ntitle: Alex\ntype: person\nstatus: active\n"
            "privacy: personal\n---\n# Alex\nAlex works on Aurora.\n",
            encoding="utf-8",
        )
        (root / "raw" / "sources" / "note.md").write_text(
            "# Imported\nEvidence marker cobalt horizon.\n",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()
        executor = ToolExecutor(vault)

        graph = executor.execute(
            "query_memory_graph",
            {"entity": "Alex"},
        )
        sources = executor.execute(
            "search_sources",
            {"query": "cobalt horizon"},
        )

        self.assertFalse(graph.is_error)
        self.assertTrue(
            graph.structured_content["relationships"]
            or graph.structured_content["claims"]
        )
        self.assertEqual(
            sources.structured_content["items"][0]["path"],
            "raw/sources/note.md",
        )
        temp.cleanup()

    def test_health_includes_memory_intelligence_coverage(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "wiki").mkdir()
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        status = vault.health_status()

        self.assertIn("memory_intelligence", status)
        self.assertIn("claims", status["memory_intelligence"])
        self.assertIn("trust_zones", status["memory_intelligence"])
        temp.cleanup()


if __name__ == "__main__":
    unittest.main()
