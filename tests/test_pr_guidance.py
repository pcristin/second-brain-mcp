"""PR feedback is advisory and never reflects contributor input into Actions."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.pr_guidance import suggestions


COMPLETE = """## What changes and why
Returning the existing fixture-marker receipt prevents a duplicate note on retry.
## How to verify
Save the same synthetic note twice. Expect one page and one commit.
## Privacy and compatibility
The existing API and storage format are unchanged.
- [x] Checked for private data
- [X] Used synthetic examples
"""


class PullRequestGuidanceTests(unittest.TestCase):
    def test_complete_pr_needs_no_issue_link(self):
        self.assertEqual(suggestions(COMPLETE.replace("\n", "\r\n")), [])

    def test_empty_prompts_and_checkbox_boilerplate_do_not_count_as_answers(self):
        template = """## What changes and why
<!-- Explain this change.
Describe an example. -->
## How to verify
TBD
## Privacy and compatibility
- [ ] Checked for private data
- [ ] Used synthetic examples
"""
        self.assertEqual(suggestions(template), suggestions(""))
        self.assertEqual(len(suggestions(template)), 4)

    def test_example_headings_and_unrelated_sections_cannot_fill_a_gap(self):
        for fence in ("```", "~~~~"):
            with self.subTest(fence=fence):
                body = COMPLETE.replace("## How to verify", "## Notes")
                body += f"{fence}md\n## How to verify\nExample only\n{fence}\n"
                result = suggestions(body)
                self.assertEqual(len(result), 1)
                self.assertIn("How to verify", result[0])

    def test_unchecked_privacy_item_gets_its_own_reminder(self):
        result = suggestions(COMPLETE.replace("[X]", "[ ]"))
        self.assertEqual(len(result), 1)
        self.assertIn("checklist", result[0])

    def test_verification_can_be_a_checklist_or_inline_command(self):
        example = "Save the same synthetic note twice. Expect one page and one commit."
        for line in ("- [x] Saved twice and verified a single page.",
                     "```python3 -m unittest``` passed."):
            with self.subTest(line=line):
                self.assertEqual(suggestions(COMPLETE.replace(example, line)), [])
        self.assertEqual(len(suggestions(COMPLETE.replace(example, "- [x] TBD"))), 1)

    def test_action_is_advisory_and_only_emits_fixed_feedback(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "pr_guidance.py"
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            summary = Path(tmp) / "summary.md"
            for body in (None, "::error::fixture-marker\n$(echo fixture-marker)", COMPLETE):
                with self.subTest(body=body):
                    event.write_text(json.dumps({"pull_request": {"body": body}}), encoding="utf-8")
                    summary.write_text("", encoding="utf-8")
                    result = subprocess.run(
                        [sys.executable, "-I", str(script)], cwd=tmp,
                        env={"GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(summary)},
                        capture_output=True, text=True, check=True,
                    )
                    report = summary.read_text(encoding="utf-8")
                    self.assertNotIn("fixture-marker", result.stdout + result.stderr + report)
                    self.assertEqual("::warning::" in result.stdout, body != COMPLETE)
                    self.assertIn("How to verify" if body != COMPLETE else "complete", report)
