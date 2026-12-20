"""Bounded offline Russian-to-English keyword expansion. Never rewrite the question."""

import json
import os
import re
import time
from functools import lru_cache
from pathlib import Path

from .local_reranker import checked_bytes
from .provider_scheduler import ProviderCallScheduler
from .retrieval import search_terms

SETTING = "SECOND_BRAIN_LOCAL_TRANSLATION_DIR"
MODEL = "Xenova/opus-mt-ru-en"
REVISION = "afe8c6c738ec81b6d033fd8f44f9678a639a7c67"
FILES = {
    "encoder_model_quantized.onnx": (
        51628446,
        "c10df0466540534bb70c4402d539c349b8bfa9968184cad89f51408cf13e7eb7",
    ),
    "decoder_model_merged_quantized.onnx": (
        58931576,
        "25e7ff97b201bce64ab9c39749761d657b70b8602bcbc1ce01c67f713e90ffdf",
    ),
    "tokenizer.json": (7205388, "981cd3d9fef6bb4dda8082afda716b65deb6717cb3ef35ac0b57002c09dec2bb"),
}
WORKER = ProviderCallScheduler(max_in_flight=1, admission_timeout_seconds=0.01)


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
        config = json.loads(checked_bytes(path / "tokenizer.json", FILES))
        # The pinned tokenizer export has a null precompiled character map
        # and points unknown tokens to the comma. Normalize before loading.
        config["normalizer"] = {"type": "NFKC"}
        config["model"]["unk_id"] = 1
        tokenizer = Tokenizer.from_str(json.dumps(config))
        ort.disable_telemetry_events()
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 1
        opt.inter_op_num_threads = 1
        opt.add_session_config_entry("session.intra_op.allow_spinning", "0")

        def session(name):
            raw = checked_bytes(path / name, FILES)
            return ort.InferenceSession(raw, opt, providers=["CPUExecutionProvider"])

        return (
            tokenizer,
            session("encoder_model_quantized.onnx"),
            session("decoder_model_merged_quantized.onnx"),
        )
    except Exception:  # noqa: BLE001 - optional native libraries have independent error types
        return None


def _translate(model, query, deadline):
    import numpy as np

    tokenizer, encoder, decoder = model
    ids = np.array([tokenizer.encode(query).ids], dtype=np.int64)
    if ids.shape[1] > 96:
        return ""
    mask = np.ones_like(ids)
    states = encoder.run(None, {"input_ids": ids, "attention_mask": mask})[0]
    cache = {
        x.name: np.empty((1, 8, 0, 64), np.float32)
        for x in decoder.get_inputs()
        if x.name.startswith("past_key_values.")
    }
    names = [x.name for x in decoder.get_outputs()]
    tokens = []
    # Marian uses the padding ID as the decoder start, and zero for EOS.
    token = 62517
    for i in range(48):
        if time.monotonic() >= deadline:
            return ""
        data = decoder.run(
            None,
            dict(
                input_ids=np.array([[token]], np.int64),
                encoder_attention_mask=mask,
                encoder_hidden_states=states,
                use_cache_branch=np.array([bool(i)]),
                **cache,
            ),
        )
        logits = data[0][0, -1, :62517]
        if not np.isfinite(logits).all():
            return ""
        token = int(np.argmax(logits))
        if token == 0:
            return tokenizer.decode(tokens)
        tokens.append(token)
        for name, value in zip(names[1:], data[1:], strict=True):
            if not i or "decoder" in name:
                cache[name.replace("present", "past_key_values")] = value
    return ""


def terms(query, translated):
    words = []
    for token in translated.split():
        word = token.strip("!?.,:;()").lower()
        if re.fullmatch("[a-z]{3,32}", word) and word not in query.lower() and word in search_terms(word):
            words.append(word)
    return " ".join(dict.fromkeys(words))[:180].strip()


def keywords(query):
    folder = directory()
    if not folder or not re.search("[а-яА-ЯёЁ]", query):
        return ""

    def run(budget):
        deadline = time.monotonic() + budget
        model = load(folder)
        return terms(query, _translate(model, query, deadline)) if model else ""

    try:
        return WORKER.call(run, timeout_seconds=0.55, diagnostic_kind="local_translation")
    except Exception:  # noqa: BLE001 - any native error must preserve the original query
        return ""
