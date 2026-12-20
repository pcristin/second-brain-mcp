"""Exercise balanced recall while a full historical metrics report is running."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_recall import RecallService
from tests.second_brain_test_support import RerankingOpenAIClient


def evaluate(root):
    wiki = root / "wiki"
    wiki.mkdir()
    for name in ("restore", "verify"):
        (wiki / f"{name}.md").write_text(f"# Snapshot {name}\nSnapshot procedure.\n")
    vault = Vault(root, openai_enabled=True, openai_client=RerankingOpenAIClient({}),
                  embedding_model="fixture", embedding_dimensions=3)
    vault.reindex_embeddings()
    log = root / METRICS_LOG_REL
    log.parent.mkdir(exist_ok=True)
    records = 40_000
    marker = "fixture_historical_tool"
    line = json.dumps(dict(tool=marker, event="tool_call", ok=True, duration_ms=42))
    with log.open("w") as handle:
        for _ in range(records):
            print(line, file=handle)
        handle.write("{unfinished\n")

    # Count historical rows decoded inside the recall interpreter. This detects
    # contention independently of CPU speed and CI scheduler noise.
    loads = json.loads
    local_rows = 0

    def count_rows(raw, *args, **kwargs):
        nonlocal local_rows
        if isinstance(raw, (bytes, bytearray)):
            tagged = raw.startswith(b'{"tool": "fixture_historical_tool"')
        else:
            tagged = raw.startswith('{"tool": "fixture_historical_tool"')
        local_rows += int(tagged)
        return loads(raw, *args, **kwargs)

    begin_report = Event()
    report_started = Event()

    def report():
        if not begin_report.wait(10):
            raise TimeoutError("recall did not reach verification")
        report_started.set()
        return vault.metrics_status()

    def verify(*args, **kwargs):
        begin_report.set()
        if not report_started.wait(10):
            raise TimeoutError("metrics report did not start")
        sleep(.04)  # Known post-retrieval work must appear in the trace.
        return vault.recall.context.verify_result(*args, **kwargs)

    service = RecallService(replace(vault.recall.context, verify_result=verify))
    with patch.object(json, "loads", count_rows), ThreadPoolExecutor(1) as pool:
        future = pool.submit(report)
        start = monotonic()
        result = service.recall_context("Snapshot", mode="balanced", limit=2)
        wall = round(1000 * (monotonic() - start))
        status = future.result(timeout=30)
    count = status["tool_calls"]["by_tool"][marker]["total"]
    stages = result["stage_timings_ms"]
    checks = {
        "counts_all_history": count == records,
        "bounded_work_in_recall_interpreter": local_rows < 100,
        "verification_timed": stages.get("verification", 0) >= 39,
        "full_time_accounted": abs(wall - stages["total"]) <= 20
                               and stages["total"] >= stages.get("core", 0) + 39,
        "balanced_recall": result["rerank_status"] == "succeeded" and not result["degraded"]
                           and len(result["recommended_context"]) == 2 and wall <= 5000,
    }
    return dict(passed=all(checks.values()), checks=checks, local_history_rows=local_rows,
                report_records=count, wall_ms=wall, stage_timings_ms=stages)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        outcome = evaluate(Path(tmp))
    print(json.dumps(outcome, indent=2))
    sys.exit(0 if outcome["passed"] else 1)
