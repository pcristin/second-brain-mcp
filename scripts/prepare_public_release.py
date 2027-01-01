#!/usr/bin/env python3
"""Prepare a private source release for review. No tag, push, upload or publication."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.verify_release_candidate import DEFAULT_GATES, verify_release_candidate


REPOSITORY = "https://github.com/pcristin/second-brain-mcp"
PUBLIC_ROOTS = {
    ".github", ".gitignore", "AGENTS.md", "CHANGELOG.md", "CONTRIBUTING.md", "LICENSE",
    "README.md", "SECURITY.md", "benchmarks", "config", "deploy", "docs", "pyproject.toml",
    "schema.md", "scripts", "second_brain_mcp", "tests", "tools", "uv.lock",
}


class CandidateError(RuntimeError):
    """A fixed diagnostic suitable for a terminal without private paths or raw logs."""


def require(ok, message):
    if not ok:
        raise CandidateError(message)


def git(root, *args, output=subprocess.PIPE):
    return subprocess.run(
        ["git", "--no-replace-objects", "-c", "tar.umask=0022", *args], cwd=root,
        check=True, stdout=output, stderr=subprocess.PIPE,
    ).stdout


def check_checkout(root, revision):
    require(re.fullmatch("[0-9a-f]{40}", revision) and
            git(root, "rev-parse", "HEAD").decode().strip() == revision,
            "Supply the full SHA of the checked-out candidate.")
    require(git(root, "rev-parse", "--is-shallow-repository").strip() == b"false",
            "Use a checkout with full history.")
    require(not git(root, "status", "--porcelain"), "Use a clean checkout.")
    require(not git(root, "ls-files", "--cached", "--ignored", "--exclude-per-directory=.gitignore"),
            "Remove tracked local or ignored files from the proposed release.")


def manifest(root, revision):
    """Check every tracked entry before creating a distributable archive."""
    files = {}
    for row in git(root, "ls-tree", "-rz", revision).split(b"\0"):
        if not row:
            continue
        header, raw_path = row.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        path = raw_path.decode()
        parts = PurePosixPath(path).parts
        require(kind == "blob" and mode in {"100644", "100755"} and parts[0] in PUBLIC_ROOTS
                and ".." not in parts and "\\" not in path and path.isprintable(),
                "Review unexpected tracked paths, links or submodules before release.")
        files[path] = (int(mode, 8) & 0o777, oid)
    return files


def write_archive(root, revision, name, public):
    """Reject export filters that would silently omit or substitute tracked content."""
    expected = manifest(root, revision)
    prefix = name + "/"
    dest = public / (name + ".tar.gz")
    with tempfile.TemporaryFile() as raw:
        git(root, "archive", "--format=tar", "--prefix=" + prefix, revision, output=raw)
        raw.seek(0)
        with tarfile.open(fileobj=raw, mode="r|") as archive:
            require(archive.pax_headers.get("comment") == revision, "Archive revision changed.")
            for member in archive:
                if member.isdir():
                    continue
                require(member.isfile() and member.name.startswith(prefix), "Unexpected archive member.")
                path = member.name[len(prefix):]
                # Git identifies blobs by the hash of this header and the raw bytes.
                digest = hashlib.sha1(f"blob {member.size}\0".encode(), usedforsecurity=False)
                with archive.extractfile(member) as data:
                    while chunk := data.read(1024 * 1024):
                        digest.update(chunk)
                require(expected.pop(path, None) == (member.mode, digest.hexdigest()),
                        "The exported content or mode differs from the Git tree.")
            require(not expected, "Git archive omitted a tracked file.")
        raw.seek(0)
        with dest.open("xb") as target, gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0) as gz:
            shutil.copyfileobj(raw, gz)
    return dest


def release_notes(root, revision, version):
    log = git(root, "show", f"{revision}:CHANGELOG.md").decode()
    sections = re.split(r"^##[ \t]+", log, flags=re.MULTILINE)[1:]
    pending = [s.partition("\n")[2].strip() for s in sections if s.partition("\n")[0].strip() == "Unreleased"]
    require(len(pending) == 1 and pending[0], "Add release highlights under one Unreleased heading.")
    section = pending[0]
    base = f"{REPOSITORY}/blob/{revision}"
    return (
        f"# Second Brain MCP v{version}\n\n{section}\n\n"
        f"[Source at {revision}]({REPOSITORY}/tree/{revision}) · "
        f"[Setup]({base}/README.md#quick-start) · "
        f"[Clients]({base}/docs/client-compatibility.md) · "
        f"[Upgrade and rollback]({base}/docs/upgrades.md) · "
        f"[Retrieval results]({base}/benchmarks/retrieval/results/excerpts-2/README.md)\n"
    )


def verify(root, revision):
    report = verify_release_candidate(root, revision=revision)
    gates = report["gates"]
    require(report["commit"] == revision and report["passed"] is True
            and report["temporary_export_removed"] is True and not report["failed_phase"]
            and [g["name"] for g in gates] == [g.name for g in DEFAULT_GATES]
            and all(g["passed"] is True and g["exit_code"] == 0 and g["timed_out"] is False for g in gates),
            "Release checks failed or are incomplete. Rerun scripts/verify_release_candidate.py privately.")
    # Keep only the evidence needed for review. Full reports include local
    # interpreter paths, diagnostic output and temporary export locations.
    evidence = []
    for gate in gates:
        row = {key: gate[key] for key in ("name", "passed", "duration_ms")}
        if gate["name"] == "unit_tests":
            counts = re.findall(r"^Ran ([0-9]+) tests? in ", gate["stderr"], flags=re.MULTILINE)
            require(counts and int(counts[-1]) > 0, "Missing unit test count.")
            row["tests"] = int(counts[-1])
        elif gate["name"] == "retrieval_regression":
            result = json.loads(gate["stdout"])
            fields = ("answerable", "complete_pages", "complete_excerpts", "negative_hits", "negative_questions")
            require(isinstance(result, dict) and result.get("passed") is True and
                    all(type(result.get(k)) is int for k in fields), "Missing retrieval check evidence.")
            row.update({key: result[key] for key in fields})
        evidence.append(row)
    return {
        "gates": evidence, "duration_ms": report["duration_ms"],
        "temporary_export_removed": report["temporary_export_removed"],
    }


def rehearse(root, revision):
    """Run the established two-history recovery drill, with networking disabled."""
    result = subprocess.run(
        ["unshare", "--user", "--map-root-user", "--net", sys.executable, "-I", "-B",
         "tests/upgrade/rehearse.py"],
        cwd=root, env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        text=True, capture_output=True, timeout=900,
    )
    lines = result.stdout.splitlines()
    header = re.fullmatch(r"Rehearsing ([0-9a-f]{40}) -> " + revision, lines[0]) if lines else None
    require(result.returncode == 0 and header and header[1] != revision and
            lines[-1] == "Later changes remain on the upgraded copy only.",
            "Offline rehearsal failed. Check namespaces and follow docs/upgrades.md.")
    return header[1]


def checklist(revision, version, previous, count):
    return f"""# Private review for Second Brain MCP v{version}

Proposed tag `v{version}` at [`{revision}`]({REPOSITORY}/commit/{revision}).
Publication requires explicit approval. This command creates no tag or release.

[Local evidence](checks.json) covers {count} release checks and an offline
upgrade and rollback from [`{previous}`]({REPOSITORY}/commit/{previous}).
[Compare the two revisions]({REPOSITORY}/compare/{previous}...{revision}).

- [ ] Confirm the merged revision, passing CI and Gitleaks. Record links to both jobs privately.
- [ ] Read [the draft notes](public/RELEASE.md) and check the client and migration limits.
- [ ] Inspect the source archive for private material and verify `sha256sum -c SHA256SUMS` in `public/`.
- [ ] Check for an existing tag and obtain explicit approval for `v{version}` and the full SHA above.

Keep this review and checks.json private. Rebuild and repeat review if the commit changes.
"""


def prepare(root, revision, out, *, progress=None):
    root = root.resolve(strict=True)
    require(out.name not in ("", ".", "..") and not out.is_symlink() and not out.exists(),
            "Choose a new candidate directory.")
    dest = out.parent.resolve(strict=True) / out.name
    require(not dest.is_relative_to(root), "Use a private destination outside the checkout.")
    check_checkout(root, revision)
    project = tomllib.loads(git(root, "show", f"{revision}:pyproject.toml").decode())["project"]
    version = project["version"]
    require(project["name"] == "second-brain-mcp" and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
            "Check the committed project name and release version.")
    notes = release_notes(root, revision, version)
    with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
        stage = Path(staging) / "candidate"
        stage.mkdir(mode=0o700)
        public = stage / "public"
        public.mkdir(mode=0o700)
        archive = write_archive(root, revision, f"second-brain-mcp-{version}", public)
        draft = public / "RELEASE.md"
        draft.write_text(notes, encoding="utf-8")
        sums = []
        for file in (archive, draft):
            with file.open("rb") as stream:
                sums.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {file.name}\n")
        (public / "SHA256SUMS").write_text("".join(sums), encoding="ascii")

        if progress:
            progress("Verified the source archive. Rehearsing upgrade and rollback offline.")
        previous = rehearse(root, revision)
        if progress:
            progress("Rehearsal passed. Running the full release checks in a clean export.")
        checks = verify(root, revision)
        evidence = {
            "commit": revision, "tree": git(root, "rev-parse", f"{revision}^{{tree}}").decode().strip(),
            "proposed_tag": f"v{version}", "python": platform.python_version(),
            "platform": platform.system(), "architecture": platform.machine(),
            "upgrade_from": previous, "upgrade_and_rollback": "passed", **checks,
        }
        (stage / "checks.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        review = checklist(revision, version, previous, len(checks["gates"]))
        (stage / "REVIEW.md").write_text(review, encoding="utf-8")
        for file in stage.rglob("*"):
            if file.is_file():
                file.chmod(0o600)
        check_checkout(root, revision)
        # Reserve the name exclusively. Replace our empty directory in one
        # same-filesystem rename so a reader cannot see a partial candidate.
        dest.mkdir(mode=0o700)
        stage.rename(dest)
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="full commit SHA of the current clean checkout")
    parser.add_argument("--out", type=Path, required=True, help="new private directory outside the checkout")
    args = parser.parse_args(argv)
    try:
        version = prepare(ROOT, args.revision, args.out, progress=lambda text: print(text, file=sys.stderr, flush=True))
    except CandidateError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as exc:
        print(f"Preparation failed ({type(exc).__name__}). Check the release runbook.", file=sys.stderr)
        return 1
    print(f"Prepared a private draft for v{version} at {args.revision}. Review REVIEW.md before approval.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
