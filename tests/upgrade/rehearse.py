"""Optional offline rehearsal in a full, trusted Git checkout. See docs/upgrades.md."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


REPO = Path(__file__).resolve().parents[2]
PRIOR = "182834f75541e3b28420fd7642690d45d488b91e"
MARKER = "raw/private/marker.txt"
TASK = "Count the triangular markers"
# Each process imports the application in the selected checkout.
CALL = """
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault

root, name, args = json.load(sys.stdin)
service = Vault(Path(root), write_enabled=True, openai_enabled=False)
if name == "rebuild":
    print(json.dumps(service.rebuild_retrieval_index()))
else:
    result = ToolExecutor(service).execute(name, args)
    if result.is_error:
        raise RuntimeError(name)
    print(json.dumps(result.structured_content))
"""


def require(ok, step):
    if not ok:
        raise RuntimeError(step)


def rehearse(work):
    env = {
        "HOME": str(work), "PATH": os.environ["PATH"], "TMPDIR": str(work),
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file",
    }

    def run(cwd, *command, data=b""):
        return subprocess.run(
            command, cwd=cwd, env=env, input=data, capture_output=True, check=True, timeout=120,
        ).stdout

    def git(repo, *args):
        return run(repo, "git", *args).decode().strip()

    def checkout(repo, source, ref, expected):
        repo.mkdir()
        git(repo, "init", "-q")
        if ref == "HEAD":
            git(repo, "bundle", "verify", source)
        git(repo, "fetch", "--no-tags", "--no-recurse-submodules", source, ref)
        require(git(repo, "rev-parse", "FETCH_HEAD") == expected, "commit mismatch")
        git(repo, "switch", "--detach", "FETCH_HEAD")
        git(repo, "fsck", "--full", "--strict")

    def python(app, *args, data=b""):
        return run(app, sys.executable, "-I", "-B", *args, data=data)

    def call(app, vault, name, **args):
        data = json.dumps([str(vault), name, args]).encode()
        return json.loads(python(app, "-c", CALL, data=data))

    def save(app, vault, title, content, **fields):
        saved = call(app, vault, "save_memory", title=title, content=content, **fields)
        require(saved["commit"]["committed"], "save did not commit")
        return saved["path"]

    def tasks(app, vault, status="open"):
        return call(app, vault, "list_commitments", today="2026-06-01", status=status)["items"]

    target = git(REPO, "rev-parse", "--verify", "HEAD^{commit}")
    require(target != PRIOR, "choose a newer checkout")
    git(REPO, "merge-base", "--is-ancestor", PRIOR, target)
    # This exercise uses one locked interpreter for both trees.
    git(REPO, "diff", "--exit-code", PRIOR, target, "--", "pyproject.toml", "uv.lock")
    prior, candidate = work / "prior", work / "candidate"
    checkout(prior, REPO, PRIOR, PRIOR)
    checkout(candidate, REPO, target, target)
    print(f"Rehearsing {PRIOR} -> {target}")

    original = work / "original"
    python(prior, "scripts/init_vault.py", "--root", original)
    source = save(prior, original, "Moon garden trial", "Triangles were visible at dusk.",
                  page_type="source")
    note = save(prior, original, "Moon garden markers", "Use triangular markers.",
                page_type="decision", sources=[source])
    blobs = {path: run(original, "git", "show", "HEAD:" + path) for path in (source, note)}
    require(source.encode() in blobs[note], "missing source reference")
    require(not tasks(prior, original), "unexpected initial tasks")
    call(prior, original, "manage_task", action="create", text=TASK,
         operation_id="count", basis="user_request")
    task, = tasks(prior, original)
    require(task["status"] == "open" and task["text"] == TASK, "missing open task")
    marker = b"moon garden fixture\n"
    (original / MARKER).parent.mkdir(parents=True, exist_ok=True)
    (original / MARKER).write_bytes(marker)
    git(original, "check-ignore", MARKER)
    history = git(original, "rev-list", "HEAD")
    require(not git(original, "status", "--porcelain"), "unexpected uncommitted fixture")

    def check(app, vault, *, standard=False):
        for path, content in blobs.items():
            digest = sha256(content).hexdigest()
            result = call(app, vault, "read_page", path=path, expected_content_sha256=digest)
            require(result["content_sha256"] == digest and result["content"].encode() == content,
                    "note or citation changed")
        require(tasks(app, vault) == [task], "task changed")
        if standard:
            require(not (vault / ".git").exists() and not (vault / MARKER).exists(),
                    "unexpected standard backup coverage")
        else:
            require((vault / MARKER).read_bytes() == marker, "ignored marker changed")
            require(git(vault, "rev-list", "HEAD") == history, "vault history changed")

    check(prior, original)
    standard = "scripts/backup_second_brain.py"
    archive = json.loads(python(prior, standard, "create", "--root", original,
                                "--output-dir", work / "standard", "--service-unit",
                                work / "no-service"))["archive"]
    python(prior, standard, "verify", archive, "--expect-query", "triangular")
    copy = work / "standard-copy"
    python(prior, standard, "restore", archive, "--target-root", copy)
    check(prior, copy, standard=True)
    print("Standard restore verified the note, citation and open task.")

    private, key, output = "scripts/private_backup_second_brain.py", work / "key", work / "private"
    python(prior, private, "init-key", "--key", key)
    receipt = json.loads(python(prior, private, "create", "--root", original, "--key", key,
                                "--application-root", prior, "--output-dir", output))
    encrypted = output / receipt["archive"]
    require(receipt["verified"] and sha256(encrypted.read_bytes()).hexdigest() == receipt["sha256"],
            "encrypted receipt mismatch")

    def restore(app, label):
        snapshot, vault = work / (label + "-snapshot"), work / label
        python(app, private, "restore", "--archive", encrypted, "--key", key, "--root", snapshot)
        recovery = snapshot / "recovery"
        manifest = json.loads((recovery / "repositories.json").read_text())
        head = history.splitlines()[0]
        require(manifest["memories"]["commit"] == head and
                manifest["application"]["commit"] == PRIOR, "bundle provenance mismatch")
        checkout(vault, recovery / "memories.bundle", "HEAD", head)
        require(not (vault / MARKER).exists() and not (vault / ".second-brain-state").exists(),
                "Git unexpectedly covered ignored data")
        git(vault, "switch", "-c", "main")
        git(vault, "config", "user.name", "Local vault")
        git(vault, "config", "user.email", "vault@example.invalid")
        # Only this known, clean fixture. Never overlay a real or dirty tree.
        for folder in ("raw", ".second-brain-state", ".second-brain-cache"):
            if (snapshot / folder).exists():
                shutil.copytree(snapshot / folder, vault / folder, dirs_exist_ok=True)
        for path, content in blobs.items():
            require((snapshot / path).read_bytes() == content, "snapshot and Git disagree")
        return vault, recovery

    upgraded, _ = restore(candidate, "upgraded")
    require(call(candidate, upgraded, "rebuild")["documents"] > 0, "empty index")
    check(candidate, upgraded)
    recalled = call(candidate, upgraded, "recall_context", mode="fast", query="Moon garden markers")
    require(note in {item["path"] for item in recalled["recommended_context"]}, "recall missed note")
    later = save(candidate, upgraded, "Marker inventory", "Counted seven markers.",
                 page_type="decision")
    require(git(upgraded, "rev-list", "HEAD^") == history and
            run(upgraded, "git", "show", "HEAD:" + later) == (upgraded / later).read_bytes(),
            "new note did not extend the restored history")
    call(candidate, upgraded, "manage_task", action="complete", task_id=task["task_id"],
         expected_version=task["version"], operation_id="done", basis="verified_completion")
    print("Upgrade preserved history and ignored data, then committed a new note and closed the task.")

    rollback, recovery = restore(prior, "rollback")
    recovered = work / "recovered"
    checkout(recovered, recovery / "application.bundle", "HEAD", PRIOR)
    require(git(recovered, "rev-list", "HEAD") == git(prior, "rev-list", "HEAD"),
            "application history changed")
    check(recovered, rollback)
    check(prior, original)
    require(not (rollback / later).exists() and (upgraded / later).is_file(), "mixed copies")
    completed, = tasks(candidate, upgraded, "done")
    require(completed["task_id"] == task["task_id"] and not tasks(candidate, upgraded),
            "upgrade state lost")
    print("Rollback recovered both histories, the note, citation, marker and open task.")
    print("Later changes remain on the upgraded copy only.")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        rehearse(Path(directory))
