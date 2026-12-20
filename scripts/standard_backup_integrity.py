"""Verify standard v1 archives in one forward pass before publication."""
from __future__ import annotations

from contextlib import nullcontext
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile


FORMAT_VERSION = 1
BLOCK_SIZE = 1024 * 1024


def _entries(manifest: dict) -> dict[str, tuple[int, str]]:
    if (not isinstance(manifest, dict) or type(manifest.get("format_version")) is not int
            or manifest["format_version"] != FORMAT_VERSION
            or not isinstance(manifest.get("files"), list)):
        raise ValueError("invalid standard backup manifest")
    entries = {}
    for item in manifest["files"]:
        if not isinstance(item, dict):
            raise ValueError("invalid backup entry")
        name, size, digest = item.get("path"), item.get("size"), item.get("sha256")
        if not isinstance(name, str) or not name or name in entries or name == "manifest.json":
            raise ValueError("invalid or duplicate backup path")
        path = PurePosixPath(name)
        if (not path.parts or path.is_absolute() or ".." in path.parts
                or path.as_posix() != name or "\x00" in name):
            raise ValueError("unsafe backup member path")
        if (type(size) is not int or size < 0 or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("invalid backup size or digest")
        entries[name] = size, digest
    if not any(name != "config/second-brain-mcp.service" for name in entries):
        raise ValueError("standard backup contains no vault files")
    return entries


def check_archive(archive: Path, destination: Path | None = None) -> int:
    """Check the entire archive, optionally materializing files in a new private tree."""
    with gzip.open(archive, "rb") as compressed, tarfile.open(
        fileobj=compressed, mode="r|", bufsize=BLOCK_SIZE
    ) as tar:
        members = iter(tar)
        header = next(members, None)
        if header is None or header.name != "manifest.json" or not header.isfile():
            raise ValueError("missing standard backup manifest")
        expected = _entries(json.load(tar.extractfile(header)))
        verified = {}
        for member in members:
            name = member.name
            if name not in expected or name in verified:
                raise ValueError("unexpected or duplicate backup member")
            size, digest = expected[name]
            target = destination / name if destination else None
            if target:
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if member.islnk():
                # The v1 writer deduplicates identical inodes. Reuse only a
                # previously verified member. Never seek backwards in gzip.
                if member.size or verified.get(member.linkname) != (size, digest):
                    raise ValueError("invalid backup hard link")
                if target:
                    shutil.copyfile(destination / member.linkname, target)
            elif member.isfile() and member.size == size:
                actual = hashlib.sha256()
                with tar.extractfile(member) as source, (target.open("xb") if target else nullcontext()) as out:
                    for block in iter(lambda: source.read(BLOCK_SIZE), b""):
                        actual.update(block)
                        if out is not None:
                            out.write(block)
                if actual.hexdigest() != digest:
                    raise ValueError("backup member digest mismatch")
            else:
                raise ValueError("invalid backup member type or size")
            if target:
                target.chmod(0o600)
            verified[name] = size, digest
        # Consume the gzip trailer so truncation and CRC errors cannot pass.
        while compressed.read(BLOCK_SIZE):
            pass
        if len(verified) != len(expected):
            raise ValueError("missing backup members")
    return len(verified)


def publish_restore(staged: Path, target: Path, *, force: bool) -> Path | None:
    """Publish only after successful archive, database and source checks."""
    if target.is_symlink() or (target.exists() and not force):
        raise FileExistsError("restore destination already exists")
    if not target.exists():
        staged.rename(target)
        return None
    marker = target / ".git"
    if not target.is_dir() or marker.is_symlink() or marker.exists():
        raise FileExistsError("restore requires a new path or a non-Git directory")
    # Keep the previous tree outside the automatically cleaned staging area
    # so even a failed rollback cannot erase it.
    holding = Path(tempfile.mkdtemp(prefix=".previous-vault-", dir=target.parent))
    previous = holding / "vault"
    try:
        target.rename(previous)
        try:
            staged.rename(target)
        except BaseException:
            previous.rename(target)
            raise
    except BaseException:
        if not previous.exists():
            holding.rmdir()
        raise
    # Standard backups omit history and some raw data. Even after a successful
    # restore the original tree can be the only copy of those files.
    return previous
