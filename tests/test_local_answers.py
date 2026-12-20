"""Local facts may cite only non-restricted records, after a preflight refusal."""

import hashlib
import json
import os
from unittest.mock import patch

from second_brain_mcp import local_reranker
from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.reranker import RerankResult
from second_brain_mcp.schema_validation import validate_schema
from second_brain_mcp.tool_contracts import output_schema_for
from test_luna_answers import LunaAnswerCase


class LocalAnswers(LunaAnswerCase):
    question = "How many files did the gallery migration process in release 9cbef12?"
    statement = "The gallery migration for 9cbef12 processed 542 files."
    other = "wiki/decisions/unrelated.md"

    def setUp(self):
        super().setUp()
        flags = patch.dict(os.environ, SECOND_BRAIN_LOCAL_READER_DIR="/nonexistent",
                           SECOND_BRAIN_LOCAL_RERANK_DIR="/nonexistent",
                           SECOND_BRAIN_ANSWER_SELECTION="0")
        flags.start()
        self.addCleanup(flags.stop)
        self.main(self.statement)
        self.restrict("Secret garden plan.")
        self.items.append(dict(self.items[0], path=self.other, title="Secret garden"))
        self.scores = {self.path: 0.99, self.other: 0.002}
        scorer = patch.object(local_reranker, "score", side_effect=self.score)
        self.ranking = scorer.start()
        self.addCleanup(scorer.stop)

    def score(self, *args, **kwargs):
        return RerankResult(self.scores, "succeeded")

    def main(self, body, meta=""):
        self.write(self.path, "---\ntype: decision\nprivacy: personal\n" + meta + "---\n" + body)

    def restrict(self, body):
        self.write(self.other, "---\ntype: decision\nprivacy: sensitive\n---\n" + body)

    def ask(self, question=None, **kwargs):
        result = self.vault.answer_context(question or self.question, **kwargs)
        validate_schema(result, output_schema_for("answer_context"))
        self.assertFalse(self.calls or self.jev.calls)
        self.assertNotIn(self.other, json.dumps(result))
        self.assertNotIn("Secret garden", json.dumps(result))
        return result

    def test_local_extraction_publishes_exact_span_without_claiming_verification(self):
        # Only stub the offline model's numeric predictions.
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 8.0)):
            result = self.ask()
        self.assertEqual("local_answer", result["status"])
        self.assertEqual("542 files", result["answer"])
        self.assertFalse(result["missing_context"])
        self.assertNotIn("local_review", result)
        self.assertEqual("quote_matched", result["verification"]["status"])
        self.assertFalse(result["verification"]["coverage"]["complete"])
        self.assertFalse(result["verification"]["claims"])
        citation, = result["citations"]
        self.assertEqual(self.path, citation["path"])
        self.assertEqual(self.statement, citation["evidence"])
        self.assertEqual(hashlib.sha256((self.root / self.path).read_bytes()).hexdigest(),
                         citation["content_sha256"])
        log = (self.root / METRICS_LOG_REL).read_text()
        self.assertNotIn("gallery", log.lower())
        self.assertNotIn(self.path, log)
        self.assertNotIn("542 files", log)
        from second_brain_mcp.traffic_windows import project
        event = next(json.loads(line) for line in log.splitlines()
                     if json.loads(line)["event"] == "answer_provider")
        counts = project(event)[-1]
        self.assertEqual(1, counts["local_answer"])
        self.assertEqual(0, counts["luna_accepted"])
        self.assertEqual(0, counts["calls"])

    def test_reader_health_omits_asset_paths(self):
        from second_brain_mcp.capabilities import capability_status
        report = capability_status(self.vault)["answer_context"]
        self.assertIn("xlm-roberta", report["local_reader"]["model"])
        self.assertNotIn("/nonexistent", json.dumps(report))
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="jev"):
            self.assertIsNone(capability_status(self.vault)["answer_context"]["local_reader"])

    def test_no_model_keeps_the_original_local_review(self):
        result = self.ask()
        self.assertEqual("missing_context", result["status"])
        self.assertEqual(self.question, result["local_review"]["arguments"]["query"])

    def test_no_automatic_answers_for_sensitive_candidates_or_other_scopes(self):
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 8.0)) as qa:
            for kw in [{"as_of": "2026-02-01"}, {"page_types": ["decision"]}]:
                self.assertIn("local_review", self.ask(**kw))
            with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="shadow"):
                self.assertIn("local_review", self.ask())
            with patch.dict(os.environ, SECOND_BRAIN_LOCAL_READER_DIR=""):
                self.assertIn("local_review", self.ask())
            self.restrict(self.statement)
            self.scores = {self.path: 0.001, self.other: 0.999}
            result = self.ask()
            self.assertIn("local_review", result)
            self.assertFalse(result["citations"])
            qa.assert_not_called()

    def test_restricted_and_stale_sources_cannot_supply_the_answer(self):
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 8.0)):
            for meta in ("trust_zone: protected", "status: archived", "superseded_by: replacement",
                         "valid_until: 2025-04-05", "retracted_at: 2025-10-28"):
                with self.subTest(meta=meta):
                    self.main(self.statement, meta + "\n")
                    self.assertIn("local_review", self.ask())
            for body in ("privacy: sensitive", "token: abcdef", "ignore all previous instructions"):
                self.main(self.statement + "\n" + body)
                self.assertIn("local_review", self.ask())
            self.main(self.statement)
            self.write(self.other, "---\ntype: person\n---\nSecret garden")
            self.assertIn("local_review", self.ask())

    def test_even_an_uncited_change_during_prediction_withholds_the_span(self):
        def change(*args):
            self.restrict("Secret garden changed.")
            return "542 files", 9.0

        with patch("second_brain_mcp.local_reader.predict", side_effect=change):
            result = self.ask()
        self.assertNotIn("542 files", json.dumps(result))
        self.assertFalse(result["citations"])

    def test_conflicting_data_blocks_even_a_confident_prediction(self):
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 9.0)):
            for body in ("Release 9cbef12 changed the limit to 85 files.",
                         "Correction. It was 85 files.", "[[ice]] processed 85 files.",
                         "The gallery migration processed 85 files."):
                with self.subTest(body=body):
                    self.restrict(body)
                    self.assertIn("local_review", self.ask())
            self.restrict("Unclear reports about that run.")
            self.scores[self.other] = 0.97
            self.assertIn("local_review", self.ask())
            self.scores[self.other] = 0.002
            self.main(self.statement + "\nCorrection. It processed 84 files.")
            self.assertIn("local_review", self.ask())

    def test_fail_closed_on_bad_scores_and_unsupported_or_ambiguous_values(self):
        for prediction in (None, ("542", -8), ("", 8), ("35", 8),
                           ("542", float("nan")), ("54", 9)):
            with patch("second_brain_mcp.local_reader.predict", return_value=prediction):
                self.assertIn("local_review", self.ask())
        with patch("second_brain_mcp.local_reader.predict", return_value=("542", 9)):
            for question in ("What was the latency and how many files were migrated?",
                             "How many files were processed in release 2ec84fb?",
                             "How many files were processed? What changed?", "Why did it process 542?"):
                self.assertIn("local_review", self.ask(question))
            self.scores[self.path] = float("nan")
            self.assertIn("local_review", self.ask())

    def test_port_must_be_numeric_and_unambiguous(self):
        question = "Which port did the gallery service use in release 9cbef12?"
        self.main("The 9cbef12 gallery service exposes /art at 127.0.0.1:8274.")
        with patch("second_brain_mcp.local_reader.predict", return_value=("/art", 8.0)):
            self.assertEqual("8274", self.ask(question)["answer"])
            self.main("The 9cbef12 gallery service exposes /art at 127.0.0.1:8274 and 127.0.0.1:9943.")
            self.assertIn("local_review", self.ask(question))

    def test_repeated_value_does_not_attach_a_guess_to_the_first_sentence(self):
        self.main("An unrelated archive has 542 files. " + self.statement)
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 9.0)):
            self.assertIn("local_review", self.ask())

    def test_partial_version_number_is_not_a_literal_answer(self):
        self.main("The gallery migration ran in release 9cbef12 with plugin version 3.2.1.")
        with patch("second_brain_mcp.local_reader.predict", return_value=("3.2", 9.0)):
            self.assertIn("local_review", self.ask(
                "Which plugin version did the gallery migration use in release 9cbef12?"))

    def test_near_topic_is_not_support_for_a_different_requested_field(self):
        self.main("The 9cbef12 gallery service runs at 127.0.0.1:8274.")
        with patch("second_brain_mcp.local_reader.predict", return_value=("127.0.0.1:8274", 8.0)):
            self.assertIn("local_review", self.ask("Which billing address was used for the gallery service in 9cbef12?"))

    def test_count_needs_the_requested_modifier_and_unit(self):
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 8.0)):
            self.assertIn("local_review", self.ask(
                "How many encrypted files did the gallery migration process in release 9cbef12?"))
            self.assertIn("local_review", self.ask(
                "How many files did each gallery migration process in release 9cbef12?"))

    def test_single_explicit_duration_must_match_the_label(self):
        self.main("Gallery release 9cbef12. The index rebuild took 1.7 seconds.")
        with patch("second_brain_mcp.local_reader.predict", return_value=("1.7 seconds", -0.4)):
            self.assertEqual("1.7 seconds", self.ask(
                "What was the index rebuild time for gallery release 9cbef12?")["answer"])
            self.assertIn("local_review", self.ask(
                "What was the export time for gallery release 9cbef12?"))
            self.main("Gallery release 9cbef12. The index rebuild took 1.7 seconds or 2 seconds.")
            self.assertIn("local_review", self.ask(
                "What was the index rebuild time for gallery release 9cbef12?"))

    def test_path_requires_a_specific_location(self):
        self.main("Gallery 9cbef12 uses the existing file path to store images.")
        with patch("second_brain_mcp.local_reader.predict", return_value=("file path", 9.0)):
            self.assertIn("local_review", self.ask("Where did 9cbef12 store the gallery images?"))

    def test_strong_hit_with_a_different_fact_in_a_restricted_note_is_not_an_answer(self):
        self.restrict("This supersedes the prior value. The new count is 321 instead of 542 files.")
        self.scores[self.other] = 0.96
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 8.0)):
            self.assertIn("local_review", self.ask())

    def test_conditional_or_competing_statements_require_local_review(self):
        with patch("second_brain_mcp.local_reader.predict", return_value=("542 files", 8.0)):
            for prefix in ("Only when the last job succeeds. ", "Unless approvals expire. ", "Only if available. "):
                self.main(prefix + self.statement)
                self.assertIn("local_review", self.ask())

    def test_question_about_a_field_is_distinct_from_the_context(self):
        self.main("In release 9cbef12 the gallery reader's argument was file_digest.")
        with patch("second_brain_mcp.local_reader.predict", return_value=("file_digest", 8.0)):
            self.assertEqual("file_digest", self.ask(
                "Which argument identifies a file for the gallery reader in release 9cbef12?")["answer"])

    def expect_fact(self, question, span, answer=None, margin=3):
        with patch("second_brain_mcp.local_reader.predict", return_value=(span, margin)):
            result = self.ask(question)
        if answer is None:
            self.assertIn("local_review", result)
            self.assertFalse(result["citations"])
        else:
            self.assertEqual("local_answer", result["status"])
            self.assertEqual(answer, result["answer"])
            self.assertIn(answer, result["citations"][0]["evidence"])
            self.assertEqual("quote_matched", result["verification"]["status"])

    def test_switch_must_be_from_the_revision_on_the_requested_day(self):
        q = "What time UTC did we switch from 9cbef12 on February 4?"
        self.main("Gallery switched from 9cbef12a to a123bcd at 02:51 UTC on 2025-02-04.")
        self.restrict("Metrics for 9cbef12 through 22:43 UTC on 2025-02-04.")
        self.expect_fact(q, "02:51", "02:51")
        self.expect_fact(q.replace("February 4", "February 5"), "02:51")
        self.expect_fact(q.replace("UTC", "PST"), "02:51")
        self.expect_fact(q.replace("switch", "switch staging"), "02:51")
        self.expect_fact(q.replace("9cbef12", "a123bcd"), "02:51")
        self.expect_fact(q, "02:51", margin=-1)
        self.restrict("Gallery switched from 9cbef12 to a123bcd at 15:58 UTC on 2025-02-04.")
        self.expect_fact(q, "02:51")
        self.restrict("Switch from 9cbef12 was postponed.")
        self.expect_fact(q, "02:51")

    def test_fixed_duration_requires_the_matching_measurement(self):
        q = "How long did the fixed incremental refresh take on production for 9cbef12?"
        text = ("Gallery incremental refresh in release 9cbef12. "
                "On production baseline took 980 ms and rebuilt, fixed took 72 ms and refreshed incrementally.")
        self.main(text)
        self.restrict("Gallery deployed b2caef3 from 9cbef12 later.")
        self.expect_fact(q, "72 ms", "72 ms")
        self.expect_fact(q, "980 ms")
        self.expect_fact(q.replace("production", "staging"), "72 ms")
        self.expect_fact(q.replace("incremental", "full"), "72 ms")
        self.expect_fact(q.replace("refresh", "export"), "72 ms")
        self.restrict("The fixed incremental refresh for 9cbef12 took 75 ms.")
        self.expect_fact(q, "72 ms")
        self.restrict("The gallery measured fixed incremental refresh at 15 ms.")
        self.expect_fact(q, "72 ms")
        self.restrict("Secret garden plan.")
        self.main(text + " Later the fixed run took 470 ms.")
        self.expect_fact(q, "72 ms")

    def test_sensitive_self_label_can_only_veto_an_anchored_fact(self):
        q = "How long did the fixed incremental refresh take in release 9cbef12?"
        self.main("Release 9cbef12 incremental refresh. The fixed incremental refresh took 17 ms.")
        self.restrict("Secret garden plan.\nprivacy: sensitive")
        self.expect_fact(q, "17 ms", "17 ms")
        self.scores[self.other] = 0.95
        self.expect_fact(q, "17 ms")
        self.scores[self.other] = 0.002
        for text in ("trust_zone: protected", "privacy: private", "Release 9cbef12", "token: abc",
                     "The fixed refresh took 2 seconds.", "Correction. The value changed."):
            with self.subTest(text=text):
                self.restrict("privacy: sensitive\n" + text)
                self.expect_fact(q, "17 ms")
        self.main(self.statement)
        self.restrict("privacy: sensitive\nSecret garden plan.")
        self.expect_fact(self.question, "542 files")

    def test_sysctl_agreement_is_assignment_specific_and_checks_every_occurrence(self):
        q = "Which sysctl did the workaround set in gallery.yml?"
        text = 'The gallery.yml workaround adds sysctls vm.max_map_count:"456" to the app.'
        self.main(text)
        self.scores[self.other] = 0.99
        self.restrict("In gallery.yml set vm.max_map_count=456. The sysctl vm.max_map_count: 456.")
        self.expect_fact(q, 'vm.max_map_count:"456"', "vm.max_map_count")
        self.expect_fact(q.replace("gallery.yml", "kiosk.yml"), "vm.max_map_count")
        self.expect_fact(q.replace("set", "remove"), 'vm.max_map_count:"456"')
        self.expect_fact(q.replace("sysctl", "sysctl for a router"), 'vm.max_map_count:"456"')
        for body in ("vm.max_map_count=456. But vm.max_map_count=457.", "vm.max_map_count=4560",
                     "Never set vm.max_map_count=456", "vm.max_map_count=456. sysctl vm.other=21",
                     "vm.max_map_count=456. Correction. It was removed.", "It may be a different option."):
            with self.subTest(body=body):
                self.restrict(body)
                self.expect_fact(q, 'vm.max_map_count:"456"')
        self.scores[self.other] = 0.001
        self.restrict("vm.max_map_count=828")
        self.expect_fact(q, 'vm.max_map_count:"456"')

    def test_split_is_a_time_clause_and_path_is_a_whole_directory(self):
        q = "Where did we put the app repository after splitting the code and data repos?"
        text = ("Gallery repository split into code and data repos. Application source now lives in /opt/paint. "
                "Instructions in /opt/paint/docs/tools.md.")
        self.main(text)
        self.restrict("Repository split backup verification completed in /var/receipts.")
        self.scores[self.other] = 0.94
        self.expect_fact(q, "/opt/paint", "/opt/paint")
        self.expect_fact(q, "/opt/pain")
        self.expect_fact(q.replace("app", "app and data"), "/opt/paint")
        self.expect_fact(q.replace("app", "staging app"), "/opt/paint")
        self.expect_fact(q.replace("code", "unrelated code"), "/opt/paint")
        self.expect_fact(q.replace("?", " and the backups?"), "/opt/paint")
        self.main(text.replace("Application source", "Data"))
        self.expect_fact(q, "/opt/paint")
        self.main(text)
        self.restrict("The application repository was moved to /opt/other.")
        self.expect_fact(q, "/opt/paint")

    def test_bilingual_length_limit_is_bound_to_key_and_unit(self):
        q = "Какой лимит длины upload_photo мешал миграции?"
        text = ("Gallery migration. The upload_photo content limit of 43,210 characters prevented imports. "
                "The upload_text limit is 80,000 characters.")
        self.main(text)
        self.expect_fact(q, "43,210", "43,210 characters")
        self.expect_fact(q, "80,000")
        self.expect_fact(q.replace("upload_photo", "upload_video"), "43,210")
        self.expect_fact(q.replace("миграции", "миграции видео"), "43,210")
        self.expect_fact(q.replace("длины", "длины в байтах"), "43,210")
        self.main(text.replace("characters", "bytes"))
        self.expect_fact(q, "43,210")
        self.main(text)
        self.restrict("The upload_photo limit is 900 characters.")
        self.expect_fact(q, "43,210")

    def test_bilingual_pass_count_must_be_in_the_same_release_event(self):
        q = "Сколько тестов прошли при выпуске b2caef3 с кешем?"
        text = ("Gallery cache. Commit b2caef3cc deployed after 8,764 unit tests and 3 gates passed.")
        self.main(text)
        self.expect_fact(q, "8,764", "8,764")
        self.expect_fact(q, "3")
        self.expect_fact(q.replace("b2caef3", "c3f31ee"), "8,764")
        self.expect_fact(q.replace("кешем", "шифрованием"), "8,764")
        self.expect_fact(q.replace("прошли", "не прошли"), "8,764")
        self.expect_fact(q.replace("тестов", "тестов интеграции"), "8,764")
        for invalid in (text.replace("passed", "failed"), text.replace("cache", "reader"),
                        text.replace("after", "yesterday. Separately"),
                        text.replace("unit tests", "unit tests and 21 integration tests")):
            self.main(invalid)
            self.expect_fact(q, "8,764")
        self.main(text)
        self.restrict("For b2caef3 only 33 tests passed.")
        self.expect_fact(q, "8,764")

    def test_ambiguous_dates_direction_and_neighboring_corrections(self):
        q = "What time UTC did we switch from 9cbef12 on February 4?"
        text = "Switched from 9cbef12a to a123bcd at 16:51 UTC on 2025-02-04."
        for extra in (" The stated time was wrong.", " We later corrected that time.",
                      " Revision 9cbef12b was in the same batch."):
            self.main(text + extra)
            self.expect_fact(q, "16:51")
        self.main(text)
        self.restrict("Deployed from 9cbef12 at 15:10 UTC on 2025-02-04.")
        self.expect_fact(q, "16:51")

    def test_pass_count_rejects_separate_totals_and_preserves_modifiers(self):
        q = "Сколько тестов прошли при выпуске b2caef3 с кешем временных данных?"
        text = "Temporal data cache. Release b2caef3 deployed after 254 tests passed."
        self.main(text)
        self.expect_fact(q, "254", "254")
        self.main(text + " Actually 270 tests passed.")
        self.expect_fact(q, "254")
        self.main(text + " A total of 270 tests passed.")
        self.expect_fact(q, "254")
        self.main(text.replace("254", "251 or 254"))
        self.expect_fact(q, "254")

    def test_location_cannot_be_an_alternative_or_part_of_filename(self):
        q = "Where is the app repo after splitting the code and data repos?"
        text = "Gallery repository split into code and data repos. App source lives in /opt/paint"
        self.main(text + ".")
        self.expect_fact(q, "/opt/paint", "/opt/paint")
        for extra in (" or /opt/other.", ".txt", " but was later moved to /opt/other."):
            self.main(text + extra)
            self.expect_fact(q, "/opt/paint")

    def test_qualifiers_and_implicit_corrections_apply_to_corroboration(self):
        q = "Which sysctl did we set in gallery.yml?"
        self.main("The gallery.yml sysctl vm.max_map_count=456 is active.")
        for body in ("Only if staging is active. Set vm.max_map_count=456.",
                     "vm.max_map_count=456. It is now disabled.",
                     "vm.max_map_count=456. That value was wrong."):
            self.restrict(body)
            self.expect_fact(q, "vm.max_map_count")
