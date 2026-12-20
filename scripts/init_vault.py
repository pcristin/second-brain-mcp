#!/usr/bin/env python3
"""Create a private, separate Git vault, leaving existing locations untouched."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

APPLICATION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APPLICATION))
from second_brain_mcp.runtime_config import vault_root


VAULT_IGNORE = """\
.env
.env.*
.oauth/
.second-brain-cache/
.second-brain-state/
.worktrees/
.venv/
backups/
backups-private/
raw/inbox/
raw/sources/
raw/assets/
raw/private/
*.key
*.pem
*.sqlite*
credentials/
"""


def initialize(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError("Choose a new directory, outside the application.")
    root = path.expanduser().resolve()
    if root.is_relative_to(APPLICATION) or APPLICATION.is_relative_to(root):
        raise ValueError("The application and vault need separate directories.")
    # Never redirect initialization to another repository via an inherited Git environment.
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        subprocess.run(["git", *args], cwd=root, env=git_env, check=True, capture_output=True)

    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    for folder in ("wiki", "reviews", "raw", ".second-brain-cache", ".second-brain-state"):
        (root / folder).mkdir(mode=0o700)
    (root / ".gitignore").write_text(VAULT_IGNORE, encoding="utf-8")
    for name, title in (("index", "Wiki Index"), ("log", "Activity Log")):
        (root / "wiki" / f"{name}.md").write_text(
            f"---\ntitle: {title}\ntype: overview\nprivacy: personal\n---\n# {title}\n",
            encoding="utf-8",
        )
    git("init", "-q", "--initial-branch=main")
    git("config", "--local", "user.name", "Local vault")
    git("config", "--local", "user.email", "vault@example.invalid")
    git("add", "--", ".gitignore", "wiki/index.md", "wiki/log.md")
    git("commit", "-q", "-m", "Initialize private vault")
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=vault_root())
    args = parser.parse_args()
    try:
        root = initialize(args.root)
    except FileExistsError:
        parser.error("The destination already exists. Choose a new directory or open the existing vault.")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(f"Initialized local vault at {root}")


if __name__ == "__main__":
    main()
