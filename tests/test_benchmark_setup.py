"""Exercise wrapper preflight without invoking a package manager or any engine."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest

from benchmarks.retrieval.client import PEERS
from benchmarks.retrieval.run import HERE


class InstallationTests(unittest.TestCase):
    def test_installation_and_adapter_pins_agree(self):
        root = HERE / "tools"
        requirements = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
        basic = [s.split()[0] for s in requirements if s.startswith("basic-memory==")]
        self.assertEqual(basic, [f"basic-memory=={PEERS['basic']}"])
        package = json.loads((root / "package.json").read_bytes())
        lock = json.loads((root / "package-lock.json").read_bytes())
        self.assertEqual(package["dependencies"]["@tobilu/qmd"], PEERS["qmd"])
        self.assertEqual(lock["packages"]["node_modules/@tobilu/qmd"]["version"], PEERS["qmd"])


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "requires the Linux wrapper")
class WrapperTests(unittest.TestCase):
    def wrapper(self, node, *options, inherited=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "source"
            script = checkout / "benchmarks/retrieval/reproduce.sh"
            script.parent.mkdir(parents=True)
            shutil.copyfile(HERE / "reproduce.sh", script)
            tools = root / "tools"
            (tools / "node_modules/@tobilu/qmd").mkdir(parents=True)
            binary = root / "bin"
            binary.mkdir()
            for name in ("realpath", "dirname", "mkdir", "env", "nice"):
                (binary / name).symlink_to(shutil.which(name))

            def stub(path, code):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("#!/bin/sh\n" + code + "\n", encoding="utf-8")
                path.chmod(0o700)

            if node:
                stub(binary / "node", 'if [ -n "$NODE_OPTIONS" ]; then echo inherited >&2; exit 1; fi\n'
                     f"echo {node}")
            stub(binary / "uv", "echo environment-checked")
            stub(binary / "unshare", "exit 1")
            stub(tools / ".venv/bin/python", "exit 1")
            # Simulate a container with an interface, no namespace permission
            # and a separate offline policy enforced by the host.
            stub(checkout / ".venv/bin/python", 'if [ "$1" = "-I" ]; then echo 1; else echo runner; fi')
            output = root / "results"
            result = subprocess.run([shutil.which("bash"), script, *options, tools, output],
                                    env={"PATH": str(binary), **(inherited or {})}, capture_output=True, text=True)
            return result, output.exists()

    def test_missing_or_wrong_node_fails_before_setup(self):
        for node in (None, "22"):
            result, created = self.wrapper(node)
            with self.subTest(node=node):
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Node 24", result.stderr)
                self.assertNotIn("environment-checked", result.stdout)
                self.assertFalse(created)

    def test_node_version_probe_does_not_receive_host_options(self):
        result, created = self.wrapper("24", "--offline-container", inherited={"NODE_OPTIONS": "--no-warnings"})
        self.assertNotIn("inherited", result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(created)

    def test_external_network_isolation_requires_explicit_container_mode(self):
        result, created = self.wrapper("24")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("offline", result.stderr)
        self.assertFalse(created)
        result, created = self.wrapper("24", "--offline-container")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(created)
        self.assertIn("Running smoke-a", result.stdout)
        self.assertIn("Running keywords", result.stdout)
