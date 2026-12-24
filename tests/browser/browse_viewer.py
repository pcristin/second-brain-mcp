"""Run the real local browse command with a synthetic collection and a changing wiki."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from wiki_viewer import snapshot, viewer


def exercise(url, code, *, edit=None):
    # The browser driver receives the temporary credential only on stdin.
    data = dict(url=url, code=code, edit=edit)
    subprocess.run(["node", Path(__file__).with_suffix(".mjs")], input=json.dumps(data),
                   check=True, text=True, timeout=60)


def main():
    browser = (os.environ.get("CHROME_PATH") or shutil.which("google-chrome")
               or shutil.which("chromium") or shutil.which("chromium-browser"))
    if not browser or not os.access(browser, os.X_OK):
        raise SystemExit("Install Chrome or Chromium, or set CHROME_PATH to its executable.")
    os.environ["CHROME_PATH"] = browser
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        with viewer(root, "--demo", "--browse") as (url, code):
            before = snapshot(root)
            exercise(url, code)
            assert before == snapshot(root)
        assert not list(root.iterdir())

        page = root / "wiki/decisions/seed-trays.md"
        page.parent.mkdir(parents=True)
        original = """---
title: Seed trays
type: decision
privacy: personal
scope: global
status: active
---
Move the trays under glass before dark.
"""
        page.write_text(original, encoding="utf-8")
        update = "\nKeep the vents open overnight.\n"
        with viewer(root, "--vault", str(root), "--browse") as (url, code):
            exercise(url, code, edit=dict(path=str(page), update=update))
        assert page.read_text(encoding="utf-8") == original + update
    print("Verified search, sources, navigation, filters, page focus and stale citation recovery.")


if __name__ == "__main__":
    main()
