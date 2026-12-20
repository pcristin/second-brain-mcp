"""Keep large historical metrics scans off the serving interpreter."""
from pathlib import Path
import json
import subprocess
import sys
from threading import Lock

# Reports can also be requested through health_status. Bound concurrent scan
# memory and I/O across both entry points while recall continues independently.
_scan_lock = Lock()
_INLINE_BYTES = 1024 * 1024
_last_prefix: tuple[Path, str, bytes] | None = None


def read_metrics(root: Path) -> dict:
    global _last_prefix
    from .metrics import METRICS_LOG_REL, metrics_status
    from .release_identity import current_release_id

    try:
        size = (root / METRICS_LOG_REL).stat().st_size
    except FileNotFoundError:
        size = 0
    if size < _INLINE_BYTES:
        return metrics_status(root)

    worker = Path(__file__).resolve()
    with _scan_lock:
        key = (root.resolve(), current_release_id(root))
        payload = _last_prefix[2] if _last_prefix and _last_prefix[:2] == key else b""
        completed = subprocess.run(
            [sys.executable, "-I", "-B", str(worker), str(key[0]), key[1]],
            input=payload, check=True, stdout=subprocess.PIPE,
        )
        # Keep one bounded checkpoint in memory, never in the vault or RPC.
        report, _, prefix = completed.stdout.partition(b"\n")
        _last_prefix = (*key, prefix)
    return json.loads(report)


if __name__ == "__main__":
    # -I excludes the caller's cwd and PYTHONPATH. Load the same trusted
    # application tree as the serving process, independently of the vault.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from second_brain_mcp.metrics import metrics_status
    from second_brain_mcp.metrics_history import HistoryCheckpoint

    checkpoint = HistoryCheckpoint(sys.stdin.buffer.read())
    report = metrics_status(Path(sys.argv[1]), release_id=sys.argv[2], checkpoint=checkpoint)
    sys.stdout.buffer.write(json.dumps(report).encode() + b"\n" + checkpoint.payload)
