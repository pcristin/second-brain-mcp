"""The optional native loader only sees an immutable, verified model."""
import fcntl
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from second_brain_mcp import local_reader


def sealed_files_available():
    if not hasattr(os, "memfd_create") or not hasattr(fcntl, "F_ADD_SEALS"):
        return False
    try:
        flags = os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING
        with os.fdopen(os.memfd_create("probe", flags), "w+b") as probe:
            seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
            fcntl.fcntl(probe, fcntl.F_ADD_SEALS, seals)
            with open(f"/proc/self/fd/{probe.fileno()}", "rb"):
                return True
    except OSError:
        return False


requires_sealed_files = unittest.skipUnless(sealed_files_available(), "sealed memfd via procfs unavailable")


class LocalInferenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.model = self.root / "model_quantized.onnx"
        self.raw = b"verified synthetic graph" * 60000
        self.model.write_bytes(self.raw)
        (self.root / "tokenizer.json").write_bytes(b"{}")
        files = {f.name: (f.stat().st_size, hashlib.sha256(f.read_bytes()).hexdigest())
                 for f in self.root.iterdir()}
        self.enterContext(patch.object(local_reader, "FILES", files))
        self.enterContext(patch.object(local_reader, "_ready", None))
        self.addCleanup(local_reader.load.cache_clear)
        self.seen = []
        self.enterContext(patch.dict(sys.modules, {
            "onnxruntime": SimpleNamespace(
                disable_telemetry_events=lambda: None,
                SessionOptions=lambda: SimpleNamespace(add_session_config_entry=lambda *args: None),
                InferenceSession=self.session,
            ),
            "tokenizers": SimpleNamespace(Tokenizer=SimpleNamespace(
                from_buffer=lambda data: SimpleNamespace(enable_truncation=lambda **kwargs: None))),
        }))

    def session(self, source, options, *, providers, enable_fallback=True):
        # Simulate a replacement between validation and native deserialization.
        self.model.write_bytes(b"replacement")
        self.seen.append(source)
        if isinstance(source, bytes):
            payload = source
        else:
            with open(source, "rb") as stream:
                payload = stream.read()
                with self.assertRaises(PermissionError):
                    with open(source, "r+b") as attacker:
                        attacker.write(b"x")
        return (hashlib.sha256(payload).digest(), providers, enable_fallback)

    @requires_sealed_files
    def test_cached_session_does_not_retain_serialized_weights_or_reopen_the_source(self):
        result = local_reader.load(str(self.root))
        self.assertIsNotNone(result)
        self.assertIs(type(self.seen[0]), str)
        self.assertEqual(result[0], (hashlib.sha256(self.raw).digest(), ["CPUExecutionProvider"], False))
        self.assertFalse(Path(self.seen[0]).exists())
        self.assertIs(local_reader.load(str(self.root)), result)

    def test_unavailable_memfd_still_loads_the_verified_bytes(self):
        with patch.object(os, "memfd_create", side_effect=PermissionError, create=True):
            result = local_reader.load(str(self.root))
        self.assertEqual(self.seen, [self.raw])
        self.assertEqual(result[0][0], hashlib.sha256(self.raw).digest())

    @unittest.skipUnless(hasattr(os, "memfd_create"), "Linux memfd")
    def test_restricted_sealing_rewinds_to_verify_the_entire_input(self):
        with patch("fcntl.fcntl", side_effect=PermissionError):
            result = local_reader.load(str(self.root))
        self.assertEqual(self.seen, [self.raw])
        self.assertEqual(result[0][0], hashlib.sha256(self.raw).digest())

    def test_restricted_procfs_uses_verified_bytes(self):
        with patch("builtins.open", side_effect=PermissionError):
            self.assertFalse(sealed_files_available())
            result = local_reader.load(str(self.root))
        self.assertIs(type(self.seen[0]), bytes)
        self.assertEqual(result[0][0], hashlib.sha256(self.raw).digest())

    @requires_sealed_files
    def test_native_failure_closes_the_snapshot_without_retrying(self):
        def fail(source, *args, **kwargs):
            self.seen.append(source)
            raise OSError("invalid graph")

        with patch("onnxruntime.InferenceSession", fail):
            self.assertIsNone(local_reader.load(str(self.root)))
        self.assertEqual(len(self.seen), 1)
        self.assertIs(type(self.seen[0]), str)
        self.assertFalse(Path(self.seen[0]).exists())

    def test_same_size_corruption_and_symlinks_never_reach_native_loader(self):
        self.model.write_bytes(b"x" * len(self.raw))
        self.assertIsNone(local_reader.load(str(self.root)))
        local_reader.load.cache_clear()
        self.model.unlink()
        (self.root / "other").write_bytes(self.raw)
        self.model.symlink_to("other")
        self.assertIsNone(local_reader.load(str(self.root)))
        self.assertEqual(self.seen, [])
