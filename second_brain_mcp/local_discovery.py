"""Local multilingual retrieval for agents. Never persists text or vectors.

A disposable background index holds document hashes and embeddings. A query
can use only entries matching its own scanned generation, even during refresh.
"""

import os
import re
import threading
from functools import lru_cache
from pathlib import Path

from . import answer_selection
from .local_reranker import checked_bytes
from .provider_scheduler import ProviderCallScheduler

SETTING = "SECOND_BRAIN_LOCAL_SEARCH_DIR"
MODEL = "Xenova/multilingual-e5-small"
REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
FILES = {
    "model_quantized.onnx": (
        118308185,
        "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    ),
    "tokenizer.json": (17082730, "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
}
WORKER = ProviderCallScheduler(max_in_flight=1)


def directory():
    return os.environ.get(SETTING, "").strip()


@lru_cache(maxsize=1)
def load(folder):
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        path = Path(folder)
        if path.is_symlink():
            return None
        raw = checked_bytes(path / "model_quantized.onnx", FILES)
        tok = Tokenizer.from_buffer(checked_bytes(path / "tokenizer.json", FILES))
        tok.enable_truncation(max_length=160)
        ort.disable_telemetry_events()
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 2
        opt.inter_op_num_threads = 1
        opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
        session = ort.InferenceSession(raw, opt, providers=["CPUExecutionProvider"])
        return session, tok
    except Exception:  # noqa: BLE001 - optional native libraries have independent error types
        return None


def encode(model, text):
    import numpy as np

    session, tok = model
    ids = np.array([tok.encode(text).ids], dtype=np.int64)
    inputs = {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)}
    hidden = session.run(None, {x.name: inputs[x.name] for x in session.get_inputs()})[0]
    vec = hidden[0].mean(axis=0)
    norm = np.linalg.norm(vec)
    if not np.isfinite(norm) or norm <= 0:
        raise ValueError("invalid local search embedding")
    return vec / norm


def record(root, path, digest):
    """Use the same restrictions as provider preflight, plus explicit privacy."""
    if path in {"wiki/log.md", "wiki/index.md"} or path.endswith("/index.md"):
        return None
    try:
        row = answer_selection._local_record(root, path)
    except (OSError, ValueError):
        return None
    if not row or row[0] != digest or row[1].get("privacy") not in {"personal", "public"}:
        return None
    return row[1:]


class Index:
    def __init__(self):
        self._lock = threading.Lock()
        self.root = None
        self.hashes = {}
        self.vectors = {}
        self.busy = False
        self.failed = False

    def refresh(self, root, hashes, model):
        """Prepare outside the wiki lock. Publish only complete snapshots."""
        vectors = self.current(root, hashes)
        for path, h in sorted(hashes.items()):
            if path in vectors:
                continue
            row = record(root, path, h)
            if row:
                meta, body = row
                text = re.sub(r"(?m)^# .+$|^Related:.*$", "", body).strip()
                passage = "passage: " + meta.get("title", "")[:180] + "\n" + text[:600]
                vectors[path] = encode(model, passage)
        with self._lock:
            self.root = root
            self.hashes = dict(hashes)
            self.vectors = vectors
            self.failed = False

    def current(self, root, hashes):
        with self._lock:
            if self.root != root:
                return {}
            return {p: v for p, v in self.vectors.items() if self.hashes[p] == hashes.get(p)}

    def schedule(self, root, hashes, folder):
        with self._lock:
            if self.busy or (self.root == root and self.hashes == hashes):
                return
            self.busy = True

        def build():
            try:
                model = load(folder)
                if model is None:
                    raise ValueError("local search unavailable")
                self.refresh(root, hashes, model)
            except Exception:  # noqa: BLE001 - keep the previous snapshot on any build error
                with self._lock:
                    self.failed = True
            finally:
                with self._lock:
                    self.busy = False

        try:
            threading.Thread(target=build, name="local-search-index", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self.busy = False
                self.failed = True

    def status(self):
        with self._lock:
            return {
                "model": MODEL,
                "revision": REVISION,
                "ready": bool(self.vectors),
                "pages": len(self.vectors),
                "refreshing": self.busy,
                "failed": self.failed,
            }


INDEX = Index()


def lookup(root, hashes, query):
    folder = directory()
    if not folder or not hashes:
        return [], False
    INDEX.schedule(root, hashes, folder)
    current = INDEX.current(root, hashes)
    if not current:
        return [], False

    def run(_budget):
        import numpy as np

        vec = encode(load(folder), "query: " + query)
        scores = np.einsum("ij,j->i", np.asarray(list(current.values())), vec)
        paths = list(current)
        ranked = [paths[i] for i in np.argsort(-scores, kind="stable")[:12] if scores[i] >= 0.79]
        # With these pinned weights even unrelated notes can score around .80.
        # Require corroboration for queries with no strong nearest neighbour.
        return ranked, bool(scores.max() < 0.82)

    return WORKER.call(run, timeout_seconds=0.20, diagnostic_kind="local_search")
