import json
import tempfile
import unittest
from pathlib import Path

from scripts.check_source_size import oversized_sources, tracked_source_files


class SourceSizeTests(unittest.TestCase):
    def test_every_tracked_source_and_test_file_is_at_most_500_lines(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(oversized_sources(root, 500), [])

    def test_tracked_source_files_uses_release_manifest_without_git_metadata(self):
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            (root / "kept.py").write_text(
                "print('kept')\n",
                encoding="utf-8",
            )
            (root / "ignored.py").write_text(
                "print('ignored')\n",
                encoding="utf-8",
            )
            (root / ".release-tracked-files.json").write_text(
                json.dumps(["kept.py"]),
                encoding="utf-8",
            )

            self.assertEqual(tracked_source_files(root), [Path("kept.py")])


if __name__ == "__main__":
    unittest.main()
