#!/usr/bin/env python3
"""Create a private, separate Git vault, leaving existing locations untouched."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

APPLICATION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APPLICATION))
from second_brain_mcp.backup_export import _publish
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
    path = path.expanduser()
    if path.is_symlink():
        raise ValueError("Choose a new directory, outside the application.")
    # Resolve the parent only. Never redirect creation through a new leaf symlink.
    root = path.parent.resolve() / path.name
    if root.is_relative_to(APPLICATION) or APPLICATION.is_relative_to(root):
        raise ValueError("The application and vault need separate directories.")
    if path.name == ".." or root.exists():
        raise FileExistsError("The destination already exists. Keep it and choose a new directory.")

    root.parent.mkdir(parents=True, exist_ok=True)
    # A crash can strand private scratch space, but never a half-built vault at
    # the requested path. Cleanup owns only the scratch directory.
    with TemporaryDirectory(prefix=".second-brain-init-", dir=root.parent) as scratch:
        staged = Path(scratch) / "vault"
        _build(staged)
        _publish_vault(staged, root)
    return root


def _publish_vault(staged: Path, root: Path) -> None:
    if os.name == "nt":
        staged.rename(root)  # On Windows rename always refuses an existing target.
        return
    # Open just the parent. Ancestors may allow traversal but deny listings.
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        parent_fd = os.open(root.parent, os.O_RDONLY | flags)
        can_sync = True
    except PermissionError:
        # A write/search-only parent allows creation, but not a syncable handle.
        search = getattr(os, "O_PATH", getattr(os, "O_SEARCH", None))
        if search is None:
            raise
        parent_fd = os.open(root.parent, search | flags)
        can_sync = False
    try:
        _publish(parent_fd, staged.relative_to(root.parent), root.name)
        if can_sync:
            try:
                os.fsync(parent_fd)
            except OSError as exc:
                raise OSError("Vault published but parent sync failed. Keep and inspect the vault.") from exc
    finally:
        os.close(parent_fd)


def _build(root: Path) -> None:
    # Never redirect initialization to another repository via an inherited Git environment.
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        try:
            subprocess.run(["git", *args], cwd=root, env=git_env, check=True, capture_output=True)
        except FileNotFoundError as exc:
            raise FileNotFoundError("Could not start Git. Check your Git installation and retry.") from exc

    root.mkdir(mode=0o700)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=vault_root())
    args = parser.parse_args()
    try:
        root = initialize(args.root)
    except FileExistsError:
        parser.error("The destination already exists. Keep it and choose a new directory with --root.")
    except KeyboardInterrupt:
        parser.exit(130, "Initialization interrupted. Retry if the path is unused. Keep any existing directory.\n")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(f"Initialized local vault at {root}")


if __name__ == "__main__":
    main()
