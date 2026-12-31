"""Stable, content-based identity for a tracked runtime release."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path


_RUNTIME_LOCKFILES = {
    "Pipfile.lock",
    "poetry.lock",
    "requirements.lock",
    "uv.lock",
}
_RUNTIME_MANIFESTS = {"pyproject.toml"}


def release_id(root: Path) -> str:
    """Hash runtime Python sources and dependency lock/manifest files.

    Git's index is preferred so wiki and other non-runtime files are excluded.
    Installed packages and data roots may not be Git repositories, so the
    fallback enumerates the runtime package and recognized root manifests.
    """
    repository = Path(root).expanduser().resolve()
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "ls-files", "-z"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        result = None

    candidates = _tracked_runtime_files(result) if result and result.returncode == 0 else []
    if not candidates:
        candidates = _filesystem_runtime_files(repository)
    return _digest_files(repository, candidates)


def diagnostic_release_id() -> str:
    """Use the service's tracked paths without running hooks or inheriting Git overrides."""
    repository = Path(__file__).resolve().parents[1]
    candidates = []
    if (repository / ".git").exists():
        # Honor custom installations, without looking in the caller's working
        # directory through a relative or empty search path entry.
        directories = os.get_exec_path() + os.defpath.split(os.pathsep)
        search = os.pathsep.join(p for p in directories if os.path.isabs(p))
        git = shutil.which("git", path=search)
        if not git:
            raise ValueError("release identity unavailable")
        try:
            with open(os.devnull, "rb") as empty:
                result = subprocess.run(
                    [git, "--no-optional-locks", "-c", "core.fsmonitor=false",
                     "-c", "core.hooksPath=" + os.devnull, "-C", str(repository), "ls-files", "-z"],
                    env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                         "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"},
                    stdin=empty, capture_output=True, check=True, timeout=5,
                )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("release identity unavailable") from error
        candidates = _tracked_runtime_files(result)
    return _digest_files(repository, candidates or _filesystem_runtime_files(repository))


def _digest_files(repository, candidates):
    digest = hashlib.sha256(b"second-brain-release-v1\0")
    for relative, path in sorted(candidates, key=lambda item: item[0]):
        digest.update(relative.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
        try:
            content = (path if path.is_absolute() else repository / path).read_bytes()
        except OSError:
            content = b"<missing>"
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


def _tracked_runtime_files(result: subprocess.CompletedProcess[bytes]) -> list[tuple[str, Path]]:
    candidates = []
    for raw_path in result.stdout.split(b"\0"):
        if not raw_path:
            continue
        relative = raw_path.decode("utf-8", errors="surrogateescape")
        path = Path(relative)
        if (
            (path.parts[:1] == ("second_brain_mcp",) and path.suffix == ".py")
            or relative in _RUNTIME_LOCKFILES
            or relative in _RUNTIME_MANIFESTS
            or (
                path.parent == Path(".")
                and path.name.startswith("requirements")
                and path.suffix in {".txt", ".lock"}
            )
        ):
            candidates.append((relative, path))
    return candidates


def _filesystem_runtime_files(repository: Path) -> list[tuple[str, Path]]:
    package = repository / "second_brain_mcp"
    manifest_root = repository
    if not package.is_dir() and repository.name == "second_brain_mcp":
        package = repository
        manifest_root = repository.parent

    candidates = [
        (
            f"second_brain_mcp/{source.relative_to(package).as_posix()}",
            source,
        )
        for source in package.rglob("*.py")
        if source.is_file()
    ] if package.is_dir() else []

    for name in sorted(_RUNTIME_LOCKFILES | _RUNTIME_MANIFESTS):
        path = manifest_root / name
        if path.is_file():
            candidates.append((name, path))
    for path in manifest_root.glob("requirements*"):
        if path.is_file() and path.suffix in {".txt", ".lock"}:
            candidates.append((path.name, path))
    return candidates


@lru_cache(maxsize=16)
def _release_id_for_started_process(repository: str) -> str:
    return release_id(Path(repository))


def current_release_id(root: Path) -> str:
    """Return the loaded runtime's once-per-process identity.

    ``root`` remains in the interface for callers that also use it as the
    metrics data root, but release identity is based on this loaded package,
    never on user-managed vault data.
    """
    del root
    package = Path(__file__).expanduser().resolve().parent
    runtime_root = package.parent if package.name == "second_brain_mcp" else package
    repository = str(runtime_root)
    return _release_id_for_started_process(repository)
