"""Optional, offline Hindsight CPU scoring for balanced recall and answer passages.

The application supplies already permitted candidates. This module has no
access to vault paths, remote clients or the query cache.
"""
from functools import lru_cache
import hashlib
import math
import os
from pathlib import Path

from .provider_scheduler import ProviderBusyError, ProviderCallScheduler, ProviderDeadlineError
from .recall_policy import DEFAULT_RERANK_STAGE_CAP_SECONDS
from .reranker import RerankResult


SETTING = "SECOND_BRAIN_LOCAL_RERANK_DIR"
DISAGREEMENT = "SECOND_BRAIN_RERANK_ON_DISAGREEMENT"
MODEL = "hindsight-ai/hs-rerank-1"
REVISION = "6bc7caf42bfcd5873ed76309cd0785cb1f550f51"
FILES = {
    "model.onnx": (160582339, "c866580692c6bf274b11ca622db4329f4cbfd6f08f96af964badc31d748ef243"),
    "tokenizer.json": (34363188, "609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f"),
}
# Agents share one CPU worker. Waiting and inference share the caller's
# deadline, so a queued read cannot extend the rerank stage.
WORKER = ProviderCallScheduler(
    max_in_flight=1, admission_timeout_seconds=DEFAULT_RERANK_STAGE_CAP_SECONDS,
)
_ready = None


def directory():
    return os.environ.get(SETTING, "").strip()


def status():
    return {"model": MODEL, "revision": REVISION, "ready": _ready,
            "provider_on_disagreement": provider_on_disagreement()}


def provider_on_disagreement():
    return os.environ.get(DISAGREEMENT, "").strip() == "1"


def checked_bytes(path, files=None):
    size, digest = (FILES if files is None else files)[path.name]
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError("missing or unexpected local model asset")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("local model asset digest mismatch")
    return raw


def _predictor(folder):
    model = checked_bytes(folder / "model.onnx")
    tokenizer = checked_bytes(folder / "tokenizer.json")
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
    encoder = Tokenizer.from_buffer(tokenizer)
    encoder.enable_truncation(max_length=256)
    pad = encoder.token_to_id("<pad>") or encoder.token_to_id("[PAD]") or 0

    def predict(query, items):
        # A single worker owns the tokenizer. Avoid an additional thread
        # pool and keep tokenization bounded even for long pasted questions.
        rows = [encoder.encode(query[:2048], f"{item['title']}\n{item['snippet']}") for item in items]
        shape = (len(rows), max(len(r.ids) for r in rows))
        ids = np.full(shape, pad, dtype=np.int64)
        mask = np.zeros(shape, dtype=np.int64)
        for i, r in enumerate(rows):
            ids[i, :len(r.ids)] = r.ids
            mask[i, :len(r.ids)] = r.attention_mask
        return session.run(["logits"], {"input_ids": ids, "attention_mask": mask})[0].ravel().tolist()

    return predict


@lru_cache(maxsize=1)
def load(folder):
    """Cache a failed startup as well. Recover by fixing assets and restarting."""
    global _ready
    try:
        predictor = _predictor(Path(folder))
    except Exception:
        _ready = False
        return None
    _ready = True
    return predictor


def score(query, items, timeout_seconds):
    folder = directory()

    def evaluate(_budget):
        predictor = load(folder)
        if predictor is None:
            raise ValueError("local reranker unavailable")
        logits = predictor(query, items)
        if len(logits) != len(items) or not all(math.isfinite(value) for value in logits):
            raise ValueError("invalid local scores")
        return {
            item["path"]: 1.0 / (1.0 + math.exp(-max(-60, min(60, logit))))
            for item, logit in zip(items, logits, strict=True)
        }

    try:
        scores = WORKER.call(evaluate, timeout_seconds=timeout_seconds, diagnostic_kind="rerank")
        return RerankResult(scores, "succeeded", attempts=1)
    except ProviderBusyError:
        return RerankResult({}, "degraded", "provider_busy")
    except ProviderDeadlineError:
        return RerankResult({}, "degraded", "deadline_exhausted", attempts=1)
    except Exception:
        return RerankResult({}, "degraded", "local_unavailable", attempts=1)
