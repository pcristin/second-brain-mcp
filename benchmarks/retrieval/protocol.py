"""Common settings and the schema for text-free retrieval measurements."""
from __future__ import annotations

import math
import re

from scripts.build_retrieval_corpus import CATEGORIES, DOMAINS, LANGUAGES
from scripts.longmemeval_corpus import SHA256

from .client import DEADLINE, ENGINES
from .metrics import CHARACTERS, K, SEED
from .tools.provenance import LOCKS


PROTOCOL = "retrieval-comparison-v1"
SIZES = {"smoke": (30, 100), "development": (120, 1000), "held-out": (600, 1000),
         "longmemeval": (500, 23867)}
EXTERNAL_CATEGORIES = ("single-session-user", "single-session-assistant", "single-session-preference",
                       "multi-session", "knowledge-update", "temporal-reasoning", "abstention")
INDEX_FIELDS = ("version", "runtime", "documents", "index_sha256")
CPU_MODEL = r"[A-Za-z0-9 ._+(),:@-]{1,200}"


def settings_for(style):
    settings = {"k": K, "characters_per_rank": CHARACTERS, "deadline_seconds": DEADLINE,
                "seed": SEED, "transport": "local-stdio", "model_calls": 0, "query_style": style,
                "basic_index_concurrency": 1}
    if style == "keywords":
        settings["reformulation"] = "two-lowest-positive-document-frequencies-v1"
    elif style != "natural":
        raise ValueError("invalid query style")
    return settings


def _fields(record, expected):
    if not isinstance(record, dict) or set(record) != set(expected):
        raise ValueError("unexpected metadata fields")


def _match(value, pattern=r"[a-f0-9]{64}"):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("invalid metadata value")


def _environment(env, peers):
    _fields(env, ("cpu", "cores", "os", "kernel", "platform", "python", "ram_mib", "runtime_sha256",
                  "harness_sha256", "revision", "dirty", "peer_install"))
    for field in ("runtime_sha256", "harness_sha256"):
        _match(env[field])
    if env["revision"] is not None:
        _match(env["revision"], r"[a-f0-9]{40}")
    if env["dirty"] is not None and type(env["dirty"]) is not bool:
        raise ValueError("invalid revision state")
    for key in ("cores", "ram_mib"):
        if env[key] is not None and (type(env[key]) is not int or env[key] < 1):
            raise ValueError("invalid host capacity")
    if env["cpu"] is not None:
        _match(env["cpu"], CPU_MODEL)
    for key in ("os", "platform", "kernel", "python"):
        _match(env[key], r"[A-Za-z0-9._+-]{1,128}")
    installed = env["peer_install"]
    if peers:
        _fields(installed, ("locks", "node_metadata_sha256", "python_metadata_sha256"))
        _fields(installed["locks"], LOCKS)
        for value in installed["locks"].values():
            _match(value)
        _match(installed["node_metadata_sha256"])
        _match(installed["python_metadata_sha256"])
    elif installed is not None:
        raise ValueError("unexpected peer metadata")


def _costs(engine, costs, external):
    measured = {"startup_ms", "index_ms", "auxiliary_bytes", "peak_kib"}
    if not external:
        measured.update(("restart_ms", "cold_ms", "shared_query_preparation_ms", "edit_ms"))
    _fields(costs, measured.union(INDEX_FIELDS))
    for name in measured:
        value = costs[name]
        if value is None and name == "edit_ms":
            continue  # A lost worker cannot run the edit probe.
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid resource cost")
    if type(costs["documents"]) is not int or costs["documents"] < 1:
        raise ValueError("invalid document count")
    _match(costs["index_sha256"])
    _match(costs["version"], r"[0-9][A-Za-z0-9.+_-]{0,63}")
    _match(costs["runtime"], ("node" if engine == "qmd" else "python") + r" [0-9]+(\.[0-9]+){2}")


def validate_manifest(meta):
    external = meta["suite"] == "longmemeval"
    inputs = {"external_sha256", "shared_sessions"} if external else {"corpus_manifest_sha256"}
    _fields(meta, inputs.union(("protocol", "suite", "engines", "questions", "repetitions", "settings",
                                 "case_digest", "snapshot_sha256", "query_sha256", "rows_sha256",
                                 "environment", "costs")))
    if meta["protocol"] != PROTOCOL or meta["suite"] not in SIZES:
        raise ValueError("unsupported protocol or workload")
    for key in ("snapshot_sha256", "query_sha256", "case_digest", "rows_sha256",
                "external_sha256" if external else "corpus_manifest_sha256"):
        _match(meta[key])
    if external and meta["external_sha256"] != SHA256:
        raise ValueError("unexpected external data")
    settings = meta["settings"]
    expected = settings_for(settings["query_style"])
    if settings != expected or any(type(settings[k]) is not type(v) for k, v in expected.items()):
        raise ValueError("incorrect protocol settings")
    engines = meta["engines"]
    if not isinstance(engines, list) or not engines or not set(engines).issubset(ENGINES):
        raise ValueError("unexpected engines")
    _environment(meta["environment"], set(engines) - {"second"})
    _fields(meta["costs"], engines)
    for engine in engines:
        _costs(engine, meta["costs"][engine], external)


def validate_public(meta, rows):
    """Narrow the export to complete workloads, known labels and opaque identifiers."""
    if meta["environment"]["dirty"] is not False:
        raise ValueError("public reports need a clean Git revision")
    _match(meta["environment"]["revision"], r"[a-f0-9]{40}")
    questions, documents = SIZES[meta["suite"]]
    if meta["questions"] != questions or any(c["documents"] != documents for c in meta["costs"].values()):
        raise ValueError("unexpected workload size")
    external = meta["suite"] == "longmemeval"
    categories = EXTERNAL_CATEGORIES if external else CATEGORIES
    for row in rows:
        _match(row["id"], r"q-[0-9a-f]{16}")
        _match(row["topic"], r"[0-9a-f]{16}" if external else r"[a-z0-9-]{1,32}")
        if (row["category"] not in categories or row["domain"] not in (None, *DOMAINS)
                or row["language"] not in (None, "en", *LANGUAGES) or row["period"] not in (None, "earlier", "later")
                or row["note_length"] not in (None, "short", "long")
                or row["evidence_position"] not in (None, "early", "late")):
            raise ValueError("unexpected public labels")
