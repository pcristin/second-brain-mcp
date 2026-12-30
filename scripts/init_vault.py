#!/usr/bin/env python3
"""Create a private, separate Git vault, leaving existing locations untouched."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

APPLICATION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APPLICATION))
from second_brain_mcp.backup_export import _directory, _publish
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
    if os.name == "nt":
        with TemporaryDirectory(prefix=".second-brain-init-", dir=root.parent) as scratch:
            staged = Path(scratch) / "vault"
            staged.mkdir(mode=0o700)
            _build(staged)
            staged.rename(root)  # On Windows rename refuses an existing target.
    else:
        with _directory(root.parent, search_only=True) as parent_fd:
            _initialize_at(parent_fd, root)
    return root


def _initialize_at(parent_fd: int, root: Path) -> None:
    # Anchor creation, publication and cleanup to the same directory, even if
    # another process moves it or replaces an ancestor with a symlink.
    name = ".second-brain-init-" + uuid4().hex
    os.mkdir(name, mode=0o700, dir_fd=parent_fd)
    staged_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)

    def still_ours():
        try:
            entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return os.path.samestat(entry, os.fstat(staged_fd))

    try:
        # Linux lets Git and the seed writers work from the open directory.
        handle = Path(f"/proc/self/fd/{staged_fd}")
        _build(handle if handle.is_dir() else root.parent / name)
        _sync_tree(staged_fd)
        with _directory(root.parent, search_only=True) as current:
            if not os.path.samestat(os.fstat(current), os.fstat(parent_fd)) or not still_ours():
                raise OSError("Vault location changed during setup. Check the path and retry.")
        _publish(parent_fd, name, root.name)
    except BaseException:
        if still_ours():
            shutil.rmtree(name, dir_fd=parent_fd)
        raise
    finally:
        os.close(staged_fd)

    try:
        sync_fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent_fd)
    except PermissionError:
        # A write/search-only parent allows creation, but not a syncable handle.
        return
    try:
        os.fsync(sync_fd)
    except OSError as exc:
        raise OSError("Vault published but parent sync failed. Keep and inspect the vault.") from exc
    finally:
        os.close(sync_fd)


def _sync_tree(directory_fd: int) -> None:
    """Flush the wiki and Git data before making the new vault visible."""
    for name in os.listdir(directory_fd):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        try:
            mode = os.fstat(fd).st_mode
            if stat.S_ISDIR(mode):
                _sync_tree(fd)
            elif stat.S_ISREG(mode):
                os.fsync(fd)
            else:
                raise OSError("Unexpected entry in new vault.")
        finally:
            os.close(fd)
    os.fsync(directory_fd)


def _build(root: Path) -> None:
    # Never redirect initialization to another repository via an inherited Git environment.
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        try:
            subprocess.run(["git", *args], cwd=root, env=git_env, check=True, capture_output=True)
        except FileNotFoundError as exc:
            raise FileNotFoundError("Could not start Git. Check your Git installation and retry.") from exc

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
