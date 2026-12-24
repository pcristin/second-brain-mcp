"""Load pinned CPU models without keeping a second copy in the Python session."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
import stat


@contextmanager
def _asset(path, size):
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("missing or unexpected local model asset")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise ValueError("missing or unexpected local model asset")
        yield stream


def _verified_bytes(stream, size, digest):
    raw = stream.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("local model asset digest mismatch")
    return raw


def checked_bytes(path, files):
    size, digest = files[path.name]
    with _asset(path, size) as stream:
        return _verified_bytes(stream, size, digest)


@contextmanager
def _snapshot(stream, size):
    """Offer a sealed Linux file when the host permits it."""
    if not hasattr(os, "memfd_create") or not hasattr(fcntl, "F_ADD_SEALS"):
        yield None
        return
    try:
        flags = os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING
        target = os.fdopen(os.memfd_create("local-model", flags), "w+b")
    except OSError:
        yield None
        return
    with target:
        try:
            remaining = size
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("incomplete local model asset")
                target.write(block)
                remaining -= len(block)
            if stream.read(1):
                raise ValueError("unexpected local model asset size")
            target.flush()
            seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
            fcntl.fcntl(target, fcntl.F_ADD_SEALS, seals)
            target.seek(0)
            # Some containers expose memfd but restrict procfs.
            with open(f"/proc/self/fd/{target.fileno()}", "rb"):
                pass
        except OSError:
            target.close()
            stream.seek(0)
            yield None
            return
        yield target


def cpu_session(path, files, *, threads=2):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    size, digest = files[path.name]
    with _asset(path, size) as stream, _snapshot(stream, size) as target:
        if target is None:
            return ort.InferenceSession(_verified_bytes(stream, size, digest), options,
                                        providers=["CPUExecutionProvider"])
        if os.fstat(target.fileno()).st_size != size or hashlib.file_digest(target, "sha256").hexdigest() != digest:
            raise ValueError("local model asset digest mismatch")
        # The pinned graphs are self-contained. Load exactly the verified bytes,
        # then close the descriptor. A provider retry must never reopen a reused fd.
        return ort.InferenceSession(f"/proc/self/fd/{target.fileno()}", options,
                                    providers=["CPUExecutionProvider"], enable_fallback=False)
