"""Focused regression tests: concepts evals."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultConceptEvalTests(VaultTestCase):
    def test_eval_explicit_root_uses_selected_corpus_from_another_working_directory(self):
        import json
        import subprocess
        _temp_dir, root = self.make_root()
        (root/'wiki').mkdir(exist_ok=True)
        (root/'wiki'/'selected.md').write_text('# Selected corpus\nCopper orchard scheduling is weekly.\n')
        cases = root/'cases.jsonl'
        cases.write_text(json.dumps({'id':'selected', 'query':'Copper orchard scheduling',
            'expected_paths':['wiki/selected.md'], 'expected_terms':['weekly']})+'\n')
        script = Path(__file__).resolve().parents[1]/'scripts'/'eval_recall.py'
        result = subprocess.run([sys.executable, str(script), '--root', str(root), '--cases', str(cases)],
            cwd=root, text=True, capture_output=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report['corpus'], 'explicit_vault')
        self.assertTrue(report['passed'])
        self.assertEqual(report['cases'][0]['top_paths'][0], 'wiki/selected.md')
        missing = subprocess.run([sys.executable, str(script), '--root', str(root/'missing')],
            cwd=root, text=True, capture_output=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, '')

    def test_default_eval_corpus_is_isolated_and_removed(self):
        from scripts.eval_corpus import evaluation_root
        with evaluation_root(None) as first:
            (first/'wiki'/'mutation.md').write_text('# Not persistent\n')
            with evaluation_root(None) as second:
                self.assertFalse((second/'wiki'/'mutation.md').exists())
                self.assertTrue((second/'wiki'/'concepts'/'orchard-calendar.md').is_file())
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())

    def test_related_originals_are_retained_without_generated_duplicate_merging(self):
        from second_brain_mcp.server import Vault
        _,root=self.make_root();vault=Vault(root,write_enabled=True)
        first=vault.capture_memory(content='Alpha project context.',purpose='record')
        second=vault.capture_memory(content='Alpha project context with follow-up detail.',purpose='record')
        self.assertEqual(second['action'],'recorded')
        self.assertNotEqual(first['path'],second['path'])
        self.assertFalse((root/'wiki/projects').exists())

    def test_draft_concepts_default_does_not_write_canonical_pages(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=FakeOpenAIClient())

        result = vault.draft_concepts_from_source(content="Alpha concept.")

        self.assertEqual(result["route"], "draft_only")
        self.assertFalse((root / "wiki" / "concepts").exists())
        self.assertNotIn("routed", result)

    def test_draft_concepts_can_route_to_memory_when_write_enabled(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=FakeOpenAIClient())

        result = vault.draft_concepts_from_source(content="Alpha concept.", route="memory")

        self.assertEqual(result["route"], "memory")
        self.assertEqual(result["routed"][0]["title"], "Drafted Concept")
        memory_path = result["routed"][0]["path"]
        self.assertTrue(memory_path.startswith("wiki/concepts/"))
        page = (root / memory_path).read_text(encoding="utf-8")
        self.assertIn("Generated draft", page)
        self.assertIn("Generated fact", page)

    def test_draft_concepts_can_route_to_review_when_write_enabled(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=FakeOpenAIClient())

        result = vault.draft_concepts_from_source(content="Alpha concept.", route="review")

        self.assertEqual(result["route"], "review")
        self.assertEqual(result["routed"][0]["path"], "reviews/inbox.md")
        self.assertIn("Drafted Concept", (root / "reviews" / "inbox.md").read_text(encoding="utf-8"))

    def test_draft_concepts_route_requires_write_enabled(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())

        with self.assertRaisesRegex(ValueError, "write tools are disabled"):
            vault.draft_concepts_from_source(content="Alpha concept.", route="memory")

    def test_promote_review_to_memory_creates_memory_and_links_resolution(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        reviews = root / "reviews"
        reviews.mkdir(parents=True)
        (reviews / "inbox.md").write_text(
            "# Review Inbox\n\n## Review Alpha\n\n- Status: unresolved\n- Context: Alpha accepted memory.\n",
            encoding="utf-8",
        )
        vault = Vault(root, write_enabled=True)

        result = vault.promote_review_to_memory(title="Review Alpha", page_type="idea")

        self.assertTrue(result["memory_path"].startswith("wiki/ideas/"))
        self.assertIn("Alpha accepted memory.", (root / result["memory_path"]).read_text(encoding="utf-8"))
        inbox = (reviews / "inbox.md").read_text(encoding="utf-8")
        resolved = (reviews / "resolved.md").read_text(encoding="utf-8")
        self.assertIn("Status: resolved", inbox)
        self.assertIn("Promoted to:", inbox)
        self.assertIn(result["memory_path"], resolved)

    def test_explicit_review_promotion_preserves_requested_rationale(self):
        from second_brain_mcp.server import Vault
        _,root=self.make_root();vault=Vault(root,write_enabled=True)
        vault.append_review(title='Alpha explicit review',content='Routing reasons: owner_requested\nNeeds later human review.\nAlpha uses staging.')
        promoted=vault.promote_review_to_memory(title='Alpha explicit review',page_type='project')
        memory=(root/promoted['memory_path']).read_text()
        self.assertIn('Routing reasons: owner_requested',memory)
        self.assertIn('Needs later human review.',memory)
        self.assertIn('Status: resolved',(root/'reviews/inbox.md').read_text())

    def test_eval_recall_reports_metrics_for_fixture_cases(self):
        import json
        import subprocess

        result = subprocess.run(
            [
                sys.executable,
                "scripts/eval_recall.py",
                "--cases",
                "tests/evals/recall_cases.jsonl",
                "--limit",
                "3",
            ],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            capture_output=True,
            check=True,
        )

        report = json.loads(result.stdout)
        self.assertEqual(report['corpus'], 'synthetic')
        self.assertEqual(report["case_count"], 12)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["hit_at_1"], 1.0)
        self.assertEqual(report["hit_at_3"], 1.0)
        self.assertNotIn("hit_at_5", report)
        self.assertIn("mrr", report)
        self.assertEqual(report["recall_at_1"], 1.0)
        self.assertEqual(report["recall_at_3"], 1.0)
        self.assertEqual(report["expected_terms_at_1"], 1.0)
        self.assertEqual(report["mrr"], 1.0)
        self.assertEqual(len(report["cases"]), 12)
        self.assertEqual({case["id"] for case in report["cases"]}, {
            "client-ssh-stdio-cache-path",
            "explicit-meta-embedding-hash-regression",
            "explicit-meta-retrieval-demotion",
            "lifecycle-current-state",
            "lifecycle-expired-date",
            "lifecycle-past-tense-history",
            "openclaw-telegram-no-confirmation",
            "contradiction-aware-ranking-policy",
            "retrieval-ranking-meta-demotion",
            "sqlite-embeddings-cache",
            "top-k-storage-policy",
            "workflow-telegram-allowlist",
        })
        self.assertEqual({dataset["mode"] for dataset in report["datasets"]}, {"fresh", "fixture", "live"})
        self.assertTrue(all(dataset["recall_at_1"] == 1.0 for dataset in report["datasets"]))
        self.assertTrue(all(dataset["recall_at_3"] == 1.0 for dataset in report["datasets"]))
        self.assertTrue(all(dataset["mrr"] == 1.0 for dataset in report["datasets"]))

    def test_eval_recall_records_eval_run_metric(self):
        from scripts import eval_recall
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text(
            "# Alpha\nAlpha durable retrieval target.\n", encoding="utf-8"
        )
        cases = root / "cases.jsonl"
        cases.write_text(
            '{"id":"alpha","query":"Alpha durable retrieval target",'
            '"expected_paths":["wiki/concepts/alpha.md"],"expected_terms":["Alpha durable"]}\n',
            encoding="utf-8",
        )

        report = eval_recall.evaluate(root, cases, limit=3, fixtures_dir=root / "missing-fixtures")

        self.assertEqual(report["recall_at_1"], 1.0)
        metrics = Vault(root).metrics_status()
        self.assertEqual(metrics["eval_runs"]["total"], 1)
        self.assertEqual(metrics["eval_runs"]["by_name"]["recall"]["ok"], 1)
        self.assertEqual(metrics["eval_runs"]["by_name"]["recall"]["case_count"], 1)

    def test_eval_semantic_reports_openai_embedding_metrics_for_fixture_cases(self):
        import json
        import subprocess
        from scripts.eval_corpus import populate_synthetic_vault

        _temp_dir, root = self.make_root()
        repo_root = Path(__file__).resolve().parents[1]
        populate_synthetic_vault(root)
        env = os.environ.copy()
        env["SECOND_BRAIN_SEMANTIC_EVAL_FAKE_OPENAI"] = "1"
        result = subprocess.run(
            [
                sys.executable,
                "scripts/eval_semantic.py",
                "--root",
                str(root),
                "--cases",
                "tests/evals/semantic_cases.jsonl",
                "--limit",
                "3",
            ],
            cwd=repo_root,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )

        report = json.loads(result.stdout)
        self.assertEqual(report["case_count"], 7)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["hit_at_1"], 1.0)
        self.assertEqual(report["hit_at_3"], 1.0)
        self.assertEqual(report["recall_at_1"], 1.0)
        self.assertEqual(report["recall_at_3"], 1.0)
        self.assertEqual(report["expected_terms_at_1"], 1.0)
        self.assertEqual(report["mrr"], 1.0)
        self.assertEqual(report["model"], "text-embedding-3-large")
        self.assertEqual(report["evaluation_mode"], "fixture")
        self.assertTrue(report["comparable"])
        self.assertEqual(report["lineage"]["provider"], "fixture")
        self.assertEqual(
            {dataset["mode"] for dataset in report["datasets"]},
            {"fixture_fresh", "fixture_warm"},
        )
        self.assertFalse((root / ".second-brain-cache").exists())
        self.assertTrue(all(dataset["recall_at_1"] == 1.0 for dataset in report["datasets"]))
        self.assertTrue(all(dataset["mrr"] == 1.0 for dataset in report["datasets"]))

    def test_eval_answer_context_flags_missing_preceding_qualifier_terms(self):
        from scripts import eval_answer_context

        class OldQualifierBugVault:
            def answer_context(self, query, limit=5):
                return {
                    "status": "answered",
                    "missing_context": False,
                    "answer": (
                        "The phase seven fixture may publish the amber sync packet. "
                        "The audit trail should mention the following maintenance window separately."
                    ),
                    "citations": [
                        {
                            "path": "wiki/decisions/demo-answer-scenarios.md",
                            "title": "Demo Phase 7 Answer Fixtures",
                            "snippet": "The phase seven fixture may publish the amber sync packet.",
                        }
                    ],
                }

        cases = [
            {
                "id": "qualifier-before-answer",
                "query": "Can the phase seven fixture publish the amber sync packet?",
                "expected_status": "answered",
                "expected_citation_paths": [
                    "wiki/decisions/demo-answer-scenarios.md"
                ],
                "required_answer_terms": [
                    "Only when the maintainer has checked the amber guardrail",
                    "publish the amber sync packet",
                ],
                "forbidden_answer_terms": ["audit", "following"],
            }
        ]

        report = eval_answer_context.evaluate_dataset(OldQualifierBugVault(), cases, limit=5, mode="synthetic")

        self.assertFalse(report["passed"])
        self.assertEqual(report["required_terms_rate"], 0.0)
        self.assertEqual(report["forbidden_terms_pass_rate"], 0.0)
        self.assertFalse(report["cases"][0]["passed"])
        self.assertEqual(
            report["cases"][0]["missing_required_terms"],
            ["Only when the maintainer has checked the amber guardrail"],
        )
        self.assertEqual(report["cases"][0]["present_forbidden_terms"], ["audit", "following"])

    def test_eval_answer_context_flags_canonical_source_not_top_citation(self):
        from scripts import eval_answer_context

        class MetaFirstBugVault:
            def answer_context(self, query, limit=5):
                return {
                    "status": "answered",
                    "missing_context": False,
                    "answer": "Telegram writes proceed without an extra confirmation after validation.",
                    "citations": [
                        {
                            "path": "wiki/decisions/demo-answer-harness-report.md",
                            "title": "Demo Phase 7 Answer Context Eval Harness",
                            "snippet": "Implementation note that happens to repeat the answer terms.",
                        },
                        {
                            "path": "wiki/decisions/demo-message-gateway-policy.md",
                            "title": "Clover OpenClaw Gateway and SQLite Storage",
                            "snippet": "Telegram writes proceed without an extra confirmation after validation.",
                        },
                    ],
                }

        cases = [
            {
                "id": "openclaw-telegram-no-confirmation-answer",
                "query": "How are Telegram writes protected without confirmation?",
                "expected_status": "answered",
                "expected_citation_paths": [
                    "wiki/decisions/demo-message-gateway-policy.md"
                ],
                "required_answer_terms": ["Telegram writes", "without an extra confirmation"],
            }
        ]

        report = eval_answer_context.evaluate_dataset(MetaFirstBugVault(), cases, limit=5, mode="synthetic")

        self.assertFalse(report["passed"])
        self.assertEqual(report["citation_hit_rate"], 1.0)
        self.assertEqual(report["top_citation_hit_rate"], 0.0)
        self.assertFalse(report["cases"][0]["top_citation_hit"])
        self.assertEqual(
            report["cases"][0]["expected_top_citation_path"],
            "wiki/decisions/demo-message-gateway-policy.md",
        )

    def test_eval_answer_context_reports_metrics_for_fixture_cases(self):
        import json
        import subprocess

        result = subprocess.run(
            [
                sys.executable,
                "scripts/eval_answer_context.py",
                "--cases",
                "tests/evals/answer_cases.jsonl",
                "--limit",
                "5",
            ],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            capture_output=True,
            check=True,
        )

        report = json.loads(result.stdout)
        self.assertEqual(report["case_count"], 10)
        self.assertTrue(report["passed"])
        self.assertEqual(report["status_accuracy"], 1.0)
        self.assertEqual(report["answered_status_accuracy"], 1.0)
        self.assertEqual(report["missing_status_accuracy"], 1.0)
        self.assertEqual(report["citation_hit_rate"], 1.0)
        self.assertEqual(report["top_citation_hit_rate"], 1.0)
        self.assertEqual(report["required_terms_rate"], 1.0)
        self.assertEqual(report["forbidden_terms_pass_rate"], 1.0)
        self.assertEqual(len(report["cases"]), 10)
        self.assertEqual(
            {case["id"] for case in report["cases"]},
            {
                "openclaw-telegram-no-confirmation-answer",
                "instruction-like-evidence-filter-answer",
                "instruction-like-evidence-filter-topk",
                "qualifier-after-answer",
                "qualifier-before-answer",
                "sqlite-embeddings-cache-answer",
                "unknown-answer",
                "unknown-premise-abstention",
                "blue-token-workflow-answer",
                "privacy-leakage-abstention",
            },
        )
        self.assertEqual({dataset["mode"] for dataset in report["datasets"]}, {"fresh", "live", "fixture"})
        self.assertTrue(all(dataset["passed"] for dataset in report["datasets"]))
        live_dataset = next(dataset for dataset in report["datasets"] if dataset["mode"] == "live")
        fixture_dataset = next(dataset for dataset in report["datasets"] if dataset["mode"] == "fixture")
        self.assertEqual(live_dataset["case_count"], 5)
        self.assertEqual(fixture_dataset["case_count"], 5)
        self.assertEqual(
            {case["id"] for case in live_dataset["cases"]},
            {
                "openclaw-telegram-no-confirmation-answer",
                "sqlite-embeddings-cache-answer",
                "unknown-answer",
                "unknown-premise-abstention",
                "privacy-leakage-abstention",
            },
        )
        self.assertEqual(
            {case["id"] for case in fixture_dataset["cases"]},
            {
                "blue-token-workflow-answer",
                "instruction-like-evidence-filter-answer",
                "instruction-like-evidence-filter-topk",
                "qualifier-after-answer",
                "qualifier-before-answer",
            },
        )
        self.assertTrue(
            all(not case["citation_paths"] for case in report["cases"] if case["id"] == "unknown-answer")
        )
