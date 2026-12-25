"""One JSON-lines transport for three local library adapters. No project or API settings inherited."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time

from .metrics import CHARACTERS, K


ADAPTERS = Path(__file__).resolve().parent / "adapters"
ENGINES = ("second", "basic", "qmd")
PEERS = {"basic": "1.1.0", "qmd": "2.9.0"}
PROBE = "zebraplumindexprobe"
DEADLINE = 10  # seconds per search


def valid_worker(engine, version, runtime):
    expected = r"node 24\.[0-9]+\.[0-9]+" if engine == "qmd" else r"python 3\.12\.[0-9]+"
    return (isinstance(version, str) and re.fullmatch(r"[0-9][A-Za-z0-9.+_-]{0,63}", version) is not None
            and version == PEERS.get(engine, version)
            and isinstance(runtime, str) and re.fullmatch(expected, runtime) is not None)


class AdapterError(Exception):
    """Only public error categories cross the benchmark boundary."""


class Disconnected(AdapterError):
    """The worker has stopped responding and cannot accept another request."""


def worker_peak(pid):
    # On Linux getrusage can include the parent's resident memory across
    # exec. VmHWM measures this worker's address space since exec.
    try:
        for line in Path(f"/proc/{pid}/status").read_bytes().splitlines():
            if line.startswith(b"VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def read_message(process, timeout):
    end = time.monotonic() + timeout
    raw = bytearray()
    while b"\n" not in raw:
        remaining = end - time.monotonic()
        if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
            raise AdapterError("timeout")
        part = os.read(process.stdout.fileno(), 65536)
        if not part:
            raise Disconnected("failed")
        raw.extend(part)
        if len(raw) > 1024 * 1024:
            raise AdapterError("invalid")
    try:
        message = json.loads(raw)
    except (UnicodeError, ValueError):
        raise AdapterError("invalid") from None
    if not isinstance(message, dict):
        raise AdapterError("invalid")
    if message.get("failed"):
        raise AdapterError("failed")
    return message


def validate(message, corpus):
    hits = message.get("hits")
    if not isinstance(hits, list) or not isinstance(message.get("degraded", False), bool):
        raise AdapterError("invalid")
    for hit in hits:
        if (not isinstance(hit, dict) or not isinstance(hit.get("path"), str) or hit["path"] not in corpus
                or not isinstance(hit.get("passages"), list)
                or not all(isinstance(s, str) for s in hit["passages"])
                or not isinstance(hit.get("truncated", False), bool)):
            raise AdapterError("invalid")
    return hits, "degraded" if message.get("degraded") else ""


def elapsed(start):
    return round((time.perf_counter() - start) * 1000, 4)


class Client:
    def __init__(self, engine, scratch, corpus, tools=None):
        if engine not in ENGINES or not corpus or any(
            not re.fullmatch(r"wiki/[0-9a-f]{16}\.md", name) or not isinstance(data, bytes)
            for name, data in corpus.items()
        ):
            raise ValueError("unsupported engine or invalid Markdown snapshot")
        self.engine = engine
        self.corpus = corpus
        self.tools = Path(tools).resolve() if tools else None
        self.scratch = scratch
        self.process = None
        self.peak_kib = 0
        self.version = None

    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="retrieval-", dir=self.scratch)
        self.base = Path(self.temp.name).resolve()
        try:
            (self.base / "home").mkdir()
            (self.base / "project/wiki").mkdir(parents=True)
            (self.base / ".benchmark").touch()
            for path in sorted(self.corpus):
                self.write(path, self.corpus[path])
            self.check_input()
        except BaseException:
            self.temp.cleanup()
            raise
        return self

    def write(self, path, data, *, edit=False):
        target = self.base / "project" / path
        if target.is_symlink() or not target.resolve().is_relative_to(self.base / "project/wiki"):
            raise ValueError("unexpected working file")
        target.write_bytes(data)
        stamp = 1759190400 + (60 if edit else 0)
        os.utime(target, (stamp, stamp))

    def check_input(self):
        root = self.base / "project"
        if {f.relative_to(root).as_posix(): f.read_bytes() for f in root.rglob("*.md")} != self.corpus:
            raise ValueError("input copy differs from frozen snapshot")

    def start(self):
        env = {"HOME": str(self.base / "home"), "LANG": "C.UTF-8", "TZ": "UTC",
               "PATH": "/usr/bin:/bin", "HF_HUB_OFFLINE": "1", "OPENBLAS_NUM_THREADS": "1",
               "BASIC_MEMORY_HOME": str(self.base / "project"),
               "BASIC_MEMORY_CONFIG_DIR": str(self.base / "config"),
               "BASIC_MEMORY_INDEX_CHANGES": "false", "BASIC_MEMORY_LOG_LEVEL": "ERROR"}
        if self.engine == "qmd":
            if not self.tools or not shutil.which("node"):
                raise AdapterError("unavailable")
            cmd = [shutil.which("node"), ADAPTERS / "qmd.mjs", self.tools / "node_modules"]
        else:
            python = self.tools / ".venv/bin/python" if self.engine == "basic" and self.tools else sys.executable
            if self.engine == "basic" and (not self.tools or not python.is_file()):
                raise AdapterError("unavailable")
            cmd = [python, "-IB", ADAPTERS / "python.py", self.engine]
        started = time.perf_counter()
        self.process = subprocess.Popen(cmd, cwd=self.base, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        ready = read_message(self.process, 90)
        self.version = ready.get("version")
        self.runtime = ready.get("runtime")
        if not valid_worker(self.engine, self.version, self.runtime):
            raise AdapterError("invalid")
        return elapsed(started)

    def request(self, command, timeout=300):
        if self.process is None:
            raise AdapterError("unavailable")
        try:
            payload = json.dumps(command, ensure_ascii=False).encode() + b"\n"
            # The pinned questions are small. Keep each write within a
            # single atomic pipe operation, even for malformed inputs.
            if len(payload) > 4096 or self.process.stdin.write(payload) != len(payload):
                raise AdapterError("invalid")
            return read_message(self.process, timeout)
        except OSError:
            raise Disconnected("failed") from None

    def inspect(self):
        indexed = self.request({"op": "inspect"}).get("indexed")
        if (not isinstance(indexed, list) or not all(
                isinstance(entry, list) and len(entry) == 2 and all(isinstance(s, str) for s in entry)
                for entry in indexed)):
            raise AdapterError("invalid")
        expected = []
        for path, body in self.corpus.items():
            if self.engine == "basic":
                body = body.decode().strip().encode()
            expected.append([path, sha256(body).hexdigest()])
        if sorted(indexed) != sorted(expected):
            raise AdapterError("invalid")
        return sha256(json.dumps(sorted(indexed), separators=(",", ":")).encode()).hexdigest()

    def prepare(self, *, restart):
        startup_ms = self.start()
        start = time.perf_counter()
        self.request({"op": "index"})
        index_ms = elapsed(start)
        index_digest = self.inspect()
        disk = sum(f.stat().st_size for f in self.base.rglob("*") if f.is_file()
                   and not f.is_relative_to(self.base / "project/wiki"))
        record = {"version": self.version, "runtime": self.runtime, "startup_ms": startup_ms, "index_ms": index_ms,
                  "auxiliary_bytes": disk, "documents": len(self.corpus), "index_sha256": index_digest}
        if restart:
            self.close()
            record["restart_ms"] = self.start()
        return record

    def search(self, query):
        start = time.perf_counter()
        try:
            message = self.request({"op": "search", "query": query, "k": K, "characters": CHARACTERS}, DEADLINE)
            hits, status = validate(message, self.corpus)
            return hits, status, elapsed(start)
        except AdapterError as exc:
            duration = elapsed(start)
            if isinstance(exc, Disconnected) or str(exc) in ("timeout", "invalid"):
                self.close(force=True)
            return [], str(exc), duration

    def edit_probe(self):
        # Explicit native rescan after the timed queries. The immutable copy
        # and all other adapters still see only the original snapshot.
        path = min(self.corpus)
        start = time.perf_counter()
        self.write(path, self.corpus[path] + f"\n{PROBE}\n".encode(), edit=True)
        self.request({"op": "index"})
        hits, error, _ = self.search(PROBE)
        if error or not hits or hits[0]["path"] != path:
            raise AdapterError("edit not visible")
        return elapsed(start)

    def close(self, *, force=False):
        proc = self.process
        if proc is None:
            return
        self.process = None
        try:
            self.peak_kib = max(self.peak_kib, worker_peak(proc.pid))
            if not force and proc.poll() is None:
                proc.stdin.write(b'{"op":"close"}\n')
                proc.stdin.close()
                read_message(proc, 15)
                proc.wait(timeout=15)
        except (OSError, AdapterError, subprocess.TimeoutExpired):
            pass
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()

    def __exit__(self, *args):
        try:
            self.close()
        finally:
            self.temp.cleanup()
