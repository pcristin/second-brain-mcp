"""Exercise publication, recovery and fresh recall through the public save path."""
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.eval_daily_workflows import seed
from second_brain_mcp import project_catalog
from second_brain_mcp.memory_operation_journal import pending_records
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_save_events import reconcile_saved_inputs
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.vault import Vault

TITLE = "Heliotrope ferry"
QUERY = "Heliotrope ferry dispatch"
CONTENT = "Heliotrope ferry dispatch uses the copper berth."


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def vault(root):
    return Vault(root, write_enabled=True, triage_config=TriageConfig(enabled=True))


def save(service):
    return service.save_memory(TITLE, CONTENT, page_type="decision", scope="ferry")


def recalled(service):
    result = service.recall_context(QUERY, mode="fast", include_recent=False, scope="ferry")
    return [item["path"] for item in result["recommended_context"] if CONTENT in item["snippet"]]


def crash_writer(root, boundary):
    def interrupt(point):
        if point == boundary or (boundary == "first_replace" and point.startswith("after_replace:")):
            os._exit(79)
    with patch("second_brain_mcp.memory_operations._fault_point", interrupt):
        save(vault(root))


def recovery(root, boundary):
    seed(root)
    reader = vault(root)
    recalled(reader)  # Warm the reader before the writer dies.
    (root / "unrelated").write_text("staged by another caller")
    git(root, "add", "unrelated")
    original = git(root, "rev-parse", "HEAD")
    child = multiprocessing.get_context("spawn").Process(target=crash_writer, args=(root, boundary))
    child.start()
    child.join(30)
    if child.is_alive():
        child.kill()
        child.join()
    assert child.exitcode == 79 and pending_records(root), boundary
    observed = recalled(reader)  # The reader itself must run recovery.
    current = git(root, "rev-parse", "HEAD")
    assert not pending_records(root) and git(root, "diff", "--cached", "--name-only") == "unrelated"
    assert git(root, "diff", "--name-only") == ""
    if boundary == "after_ref_update":
        assert current != original and len(observed) == 1
        assert CONTENT in git(root, "show", current + ":" + observed[0])
        reconcile_saved_inputs(reader)
        jobs = [job for job in TriageStore(root).jobs() if job["path"] == observed[0]]
        assert len(jobs) == 1 and jobs[0]["state"] == "ready" and jobs[0]["commit_rev"] == current
        assert save(reader)["duplicate_of"] == observed[0] and git(root, "rev-parse", "HEAD") == current
    else:
        assert current == original and not observed
        receipt = save(reader)
        assert receipt["commit"]["committed"] and recalled(reader) == [receipt["path"]]
    return True


def concurrent_read(root):
    seed(root)
    entered, release = Event(), Event()
    class HoldingRefresh(Vault):
        def _maybe_auto_reindex_embeddings(self):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("post-commit refresh was never released")
            return super()._maybe_auto_reindex_embeddings()
    reader = vault(root)
    recalled(reader)
    writer = HoldingRefresh(root, write_enabled=True, triage_config=TriageConfig(enabled=True))
    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(save, writer)
        try:
            assert entered.wait(10)
            reading = pool.submit(recalled, reader)
            paths = reading.result(timeout=2)
        finally:
            release.set()
        receipt = saving.result(timeout=10)
    job = TriageStore(root).jobs()[0]
    return paths == [receipt["path"]] and job["commit_rev"] == receipt["commit"]["rev"]


def catalog_work(root):
    seed(root)
    for i in range(100):
        (root / "wiki" / f"ordinary-{i}.md").write_text("Ordinary context")
    writer = vault(root)
    save(writer)
    with patch.object(project_catalog, "validate_canonical_path",
                      wraps=project_catalog.validate_canonical_path) as validate:
        receipt = writer.save_memory("Second crossing", "Alternate sailing.", page_type="log")
    checked = [call.args[1] for call in validate.call_args_list]
    return receipt["classification"]["status"] == "queued" and not any("ordinary-" in p for p in checked)


def main():
    checks = {}
    for name, case in [("partial_write_rolled_back", lambda r: recovery(r, "first_replace")),
                       ("committed_write_recovered", lambda r: recovery(r, "after_ref_update")),
                       ("fresh_read_during_postcommit_refresh", concurrent_read),
                       ("unchanged_catalog_paths_not_revalidated", catalog_work)]:
        with tempfile.TemporaryDirectory() as d:
            try:
                checks[name] = case(Path(d))
            except Exception as exc:
                checks[name] = False
                print(f"{name} failed: {type(exc).__name__} {exc}", file=sys.stderr)
    print(json.dumps({"passed": all(checks.values()), "checks": checks}))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
