"""CPU-only question answering. Return a slice of the input, never decoded model text."""
from functools import lru_cache
import os
from pathlib import Path

from .local_reranker import checked_bytes
from .provider_scheduler import ProviderCallScheduler

SETTING = "SECOND_BRAIN_LOCAL_READER_DIR"
MODEL = "onnx-community/xlm-roberta-base-squad2-distilled-ONNX"
REVISION = "484112fae76dde6ad01b640192d559cbc2d488e1"
FILES = {
    "model_quantized.onnx": (278655643, "7e9eb6a4b524a076b137eb976d0457378216e195b218a4d63fd6f4f694bc26cc"),
    "tokenizer.json": (17082734, "3a56def25aa40facc030ea8b0b87f3688e4b3c39eb8b45d5702b3a1300fe2a20"),
}
WORKER = ProviderCallScheduler(max_in_flight=1)
_ready = None


def directory():
    return os.environ.get(SETTING, "").strip()


def status():
    return {"model": MODEL, "revision": REVISION, "ready": _ready}


@lru_cache(maxsize=1)
def load(folder):
    global _ready
    try:
        path = Path(folder)
        if path.is_symlink():
            raise ValueError("unexpected local model directory")
        raw = checked_bytes(path / "model_quantized.onnx", FILES)
        tokenizer = checked_bytes(path / "tokenizer.json", FILES)
        import onnxruntime as ort
        from tokenizers import Tokenizer

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        session = ort.InferenceSession(raw, options, providers=["CPUExecutionProvider"])
        encoder = Tokenizer.from_buffer(tokenizer)
        encoder.enable_truncation(max_length=384, stride=88, strategy="only_second")
    except Exception:
        _ready = False
        return None
    _ready = True
    return session, encoder


def _read(model, query, text):
    import numpy as np

    session, encoder = model
    first = encoder.encode(query, text)
    if len(first.overflowing) > 2:
        return None
    best = None
    for row in [first, *first.overflowing]:
        start, end = (v[0] for v in session.run(None, {
            "input_ids": np.array([row.ids], dtype=np.int64),
            "attention_mask": np.array([row.attention_mask], dtype=np.int64),
        }))
        if not (np.isfinite(start).all() and np.isfinite(end).all()):
            return None
        offsets = row.offsets
        # Position zero represents no answer. Exclude question and special tokens.
        valid = [i for i, seq in enumerate(row.sequence_ids)
                 if seq == 1 and offsets[i][1] > offsets[i][0]]
        if not valid:
            return None
        empty = start[0] + end[0]
        margin, left, right = max(
            (float(start[i] + end[j] - empty), offsets[i][0], offsets[j][1])
            for n, i in enumerate(valid) for j in valid[n:n + 25]
        )
        if best is None or margin > best[1]:
            best = text[left:right].strip(), margin
    return best


def predict(query, body):
    folder = directory()
    if not folder or len(query) > 400 or len(body) > 6000:
        return None

    def run(_budget):
        model = load(folder)
        return _read(model, query, body) if model else None

    try:
        return WORKER.call(run, timeout_seconds=2.5, diagnostic_kind="local_reader")
    except Exception:
        # Missing optional runtime, saturation or a prediction failure all abstain.
        return None
