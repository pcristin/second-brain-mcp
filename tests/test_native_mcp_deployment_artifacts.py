"""Security-boundary tests for native MCP deployment artifacts."""

from __future__ import annotations

from collections import Counter
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from second_brain_mcp.native_server import NativeServerSettings


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MCP_PUBLIC_IPV4 = "192.0.2.42"


def _listen_directives(relative_path: str) -> Counter[str]:
    text = (REPOSITORY_ROOT / relative_path).read_text(encoding="utf-8")
    return Counter(
        match.group(1).strip()
        for match in re.finditer(r"(?m)^\s*listen\s+([^;]+);", text)
    )


def _exec_start(relative_path: str) -> str:
    lines = (
        REPOSITORY_ROOT / relative_path
    ).read_text(encoding="utf-8").splitlines()
    exec_starts = [
        line.removeprefix("ExecStart=")
        for line in lines
        if line.startswith("ExecStart=")
    ]
    if len(exec_starts) != 1:
        raise AssertionError(
            f"expected exactly one ExecStart in {relative_path}, "
            f"found {len(exec_starts)}"
        )
    return exec_starts[0]


def _service_environment(relative_path: str) -> dict[str, str]:
    lines = (
        REPOSITORY_ROOT / relative_path
    ).read_text(encoding="utf-8").splitlines()
    environ = {}
    for line in lines:
        if not line.startswith("Environment="):
            continue
        key, separator, value = line.removeprefix("Environment=").partition("=")
        if not separator:
            raise AssertionError(
                f"expected KEY=VALUE environment assignment in {relative_path}"
            )
        environ[key] = value
    return environ


def _run_staged_certbot_hook(lineage: str) -> list[str]:
    hook = (
        REPOSITORY_ROOT / "deploy/certbot/second-brain-mcp-nginx"
    ).read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        calls = root / "calls"
        nginx = root / "nginx"
        systemctl = root / "systemctl"
        nginx.write_text(
            f"#!/bin/sh\nprintf 'nginx:%s\\n' \"$*\" >> {calls}\n",
            encoding="utf-8",
        )
        systemctl.write_text(
            f"#!/bin/sh\nprintf 'systemctl:%s\\n' \"$*\" >> {calls}\n",
            encoding="utf-8",
        )
        nginx.chmod(0o755)
        systemctl.chmod(0o755)
        staged = root / "hook"
        staged.write_text(
            hook.replace("/usr/sbin/nginx", str(nginx)).replace(
                "/usr/bin/systemctl", str(systemctl)
            ),
            encoding="utf-8",
        )
        staged.chmod(0o755)
        completed = subprocess.run(
            [str(staged)],
            env={**os.environ, "RENEWED_LINEAGE": lineage},
            text=True,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            raise AssertionError(
                f"hook failed: stdout={completed.stdout!r} "
                f"stderr={completed.stderr!r}"
            )
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []


class NativeMcpDeploymentArtifactTests(unittest.TestCase):
    def test_mcp_service_does_not_force_session_idle_expiry(self) -> None:
        environ = _service_environment("deploy/second-brain-mcp.service")
        settings = NativeServerSettings.from_env(
            {**environ, "SECOND_BRAIN_MCP_HTTP_TOKEN": "t" * 32}
        )

        self.assertIsNone(settings.session_idle_timeout_seconds)
        self.assertFalse(settings.write_enabled)
        self.assertFalse(settings.openai_enabled)
        self.assertIsNone(settings.oauth_state_path)
        self.assertEqual(settings.public_url, f"http://127.0.0.1:{settings.port}")

    def test_embedding_worker_uses_project_virtualenv_python(self) -> None:
        self.assertEqual(
            _exec_start("deploy/second-brain-embedding-worker.service"),
            (
                "/opt/second-brain/.venv/bin/python "
                "/opt/second-brain/scripts/drain_embedding_queue.py "
                "--root /var/lib/second-brain/vault --max-jobs 4"
            ),
        )

    def test_bootstrap_listens_only_on_dedicated_mcp_ipv4(self) -> None:
        self.assertEqual(
            _listen_directives(
                "deploy/nginx/second-brain-mcp-bootstrap.conf"
            ),
            Counter(
                {
                    f"{MCP_PUBLIC_IPV4}:80 default_server": 1,
                    f"{MCP_PUBLIC_IPV4}:80": 1,
                }
            ),
        )

    def test_tls_vhost_listens_only_on_dedicated_mcp_ipv4(self) -> None:
        self.assertEqual(
            _listen_directives("deploy/nginx/second-brain-mcp.conf"),
            Counter(
                {
                    f"{MCP_PUBLIC_IPV4}:80 default_server": 1,
                    f"{MCP_PUBLIC_IPV4}:80": 1,
                    f"{MCP_PUBLIC_IPV4}:443 ssl default_server": 1,
                    f"{MCP_PUBLIC_IPV4}:443 ssl": 1,
                }
            ),
        )

    def test_tls_vhost_rate_limits_requests_without_capping_connections(self) -> None:
        text = (
            REPOSITORY_ROOT / "deploy/nginx/second-brain-mcp.conf"
        ).read_text(encoding="utf-8")

        self.assertIn(
            "limit_req zone=second_brain_mcp burst=20 nodelay;",
            text,
        )
        self.assertNotIn("limit_conn", text)

    def test_certbot_hook_ignores_unrelated_lineage(self) -> None:
        self.assertEqual(
            _run_staged_certbot_hook(
                "/etc/letsencrypt/live/wa.untrusted.example.org"
            ),
            [],
        )

    def test_certbot_hook_parses_then_reloads_for_mcp_lineage(self) -> None:
        self.assertEqual(
            _run_staged_certbot_hook(
                "/etc/letsencrypt/live/mcp.example.org"
            ),
            ["nginx:-t", "systemctl:reload nginx.service"],
        )


if __name__ == "__main__":
    unittest.main()
