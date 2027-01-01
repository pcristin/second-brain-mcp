#!/usr/bin/env python3
"""Verify an exact Second Brain Git commit in an isolated export."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ReleaseVerificationError(RuntimeError):
    def __init__(self, phase: str, message: str) -> None:
        super().__init__(message)
        self.phase = phase


@dataclass(frozen=True)
class Gate:
    name: str
    command: tuple[str, ...]


DEFAULT_GATES = (
    Gate(
        "unit_tests",
        ("{python}", "-m", "unittest", "discover", "-s", "tests"),
    ),
    Gate("memory_p1", ("{python}", "scripts/eval_memory_p1.py")),
    Gate("capture", ("{python}", "scripts/eval_capture.py")),
    Gate("attributed_capture", ("{python}", "scripts/eval_attributed_capture_release.py")),
    Gate("recall", ("{python}", "scripts/eval_recall.py")),
    Gate("retrieval_regression", ("{python}", "scripts/eval_retrieval_regression.py")),
    Gate("mixed_recall", ("{python}", "scripts/eval_mixed_recall.py")),
    Gate("russian_reminders", ("{python}", "scripts/eval_russian_reminders.py")),
    Gate("postwrite_rerank", ("{python}", "scripts/eval_postwrite_rerank.py")),
    Gate("fast_overlap", ("{python}", "scripts/eval_fast_overlap.py")),
    Gate("canonical_write_lock", ("{python}", "scripts/eval_canonical_write_lock.py")),
    Gate("worker_refresh", ("{python}", "scripts/eval_worker_refresh.py")),
    Gate("recall_metrics_overlap", ("{python}", "scripts/eval_recall_metrics_overlap.py")),
    Gate("balanced_deadline", ("{python}", "scripts/eval_balanced_deadline.py")),
    Gate("recall_recovery", ("{python}", "scripts/eval_recall_recovery.py")),
    Gate(
        "answer_context",
        ("{python}", "scripts/eval_answer_context.py"),
    ),
    Gate(
        "semantic_fixture",
        ("{python}", "scripts/eval_semantic.py", "--mode", "fixture"),
    ),
    Gate("source_size", ("{python}", "scripts/check_source_size.py")),
    Gate("slo_policy", ("{python}", "scripts/eval_slo_policy.py")),
)


def resolve_commit(repo_root: Path, revision: str) -> str:
    result = subprocess.run(
        [
            "git",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{revision}^{{commit}}",
        ],
        cwd=repo_root,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise ReleaseVerificationError(
            "resolve_revision",
            result.stderr.strip() or f"invalid Git revision: {revision}",
        )
    return result.stdout.strip()


def export_commit(repo_root: Path, commit: str, destination: Path) -> None:
    # Operation journals grow with the vault. Never buffer the archive in RAM.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            ["git", "archive", "--format=tar", commit],
            cwd=repo_root,
            stdout=output,
            stderr=subprocess.PIPE,
            check=False,
        )
        if result.returncode != 0:
            raise ReleaseVerificationError(
                "export_commit",
                result.stderr.decode("utf-8", errors="replace").strip(),
            )
        destination.mkdir(parents=True, exist_ok=False)
        output.seek(0)
        with tarfile.open(fileobj=output, mode="r|") as archive:
            archive.extractall(destination, filter="data")
    tree = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "-z", commit],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if tree.returncode != 0:
        raise ReleaseVerificationError(
            "export_manifest",
            tree.stderr.decode("utf-8", errors="replace").strip(),
        )
    tracked_paths = [
        item.decode("utf-8")
        for item in tree.stdout.split(b"\0")
        if item
    ]
    (destination / ".release-tracked-files.json").write_text(
        json.dumps(tracked_paths, indent=2) + "\n",
        encoding="utf-8",
    )


def _gate_environment(export_root: Path) -> dict[str, str]:
    home = export_root / ".release-home"
    home.mkdir(exist_ok=True)
    return {
        "HOME": str(home),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONPATH": str(export_root),
        "TZ": "UTC",
    }


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def prepare_release_runtime(export_root: Path, uv_executable: str) -> Path:
    if not (export_root / "pyproject.toml").is_file():
        return Path(sys.executable)
    try:
        result = subprocess.run(
            [uv_executable, "sync", "--locked", "--no-install-project"],
            cwd=export_root,
            env=_gate_environment(export_root),
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise ReleaseVerificationError("prepare_runtime", str(exc)) from exc
    if result.returncode != 0:
        raise ReleaseVerificationError("prepare_runtime", result.stderr.strip())
    runtime_python = export_root / ".venv" / "bin" / "python"
    if not runtime_python.is_file() or not os.access(runtime_python, os.X_OK):
        raise ReleaseVerificationError(
            "prepare_runtime",
            "uv sync did not create an executable locked interpreter",
        )
    return runtime_python


def _run_gate(
    gate: Gate,
    export_root: Path,
    timeout_seconds: float,
    python_executable: Path,
) -> dict[str, Any]:
    started = time.monotonic()
    command = [
        str(python_executable) if token == "{python}" else token
        for token in gate.command
    ]
    try:
        result = subprocess.run(
            command,
            cwd=export_root,
            env=_gate_environment(export_root),
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
        return {
            "name": gate.name,
            "command": command,
            "exit_code": result.returncode,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timed_out": False,
            "passed": result.returncode == 0,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "name": gate.name,
            "command": command,
            "exit_code": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "stdout": _text(exc.stdout),
            "stderr": _text(exc.stderr),
            "timed_out": True,
            "passed": False,
        }
    except OSError as exc:
        return {
            "name": gate.name,
            "command": command,
            "exit_code": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "stdout": "",
            "stderr": str(exc),
            "timed_out": False,
            "passed": False,
        }


def verify_release_candidate(
    repo_root: Path,
    *,
    revision: str = "HEAD",
    gates: tuple[Gate, ...] = DEFAULT_GATES,
    timeout_seconds: float = 900.0,
    temp_parent: Path | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    report: dict[str, Any] = {
        "revision": revision,
        "commit": "",
        "passed": False,
        "failed_phase": "",
        "gates": [],
        "duration_ms": 0,
        "temporary_export_removed": True,
    }
    try:
        report["commit"] = resolve_commit(repo_root, revision)
    except ReleaseVerificationError as exc:
        report["failed_phase"] = exc.phase
        report["error"] = str(exc)
        report["duration_ms"] = int(
            (time.monotonic() - started) * 1000
        )
        return report

    export_root: Path | None = None
    with tempfile.TemporaryDirectory(
        prefix="second-brain-release-",
        dir=temp_parent,
    ) as temp_name:
        export_root = Path(temp_name) / "candidate"
        try:
            export_commit(repo_root, report["commit"], export_root)
        except ReleaseVerificationError as exc:
            report["failed_phase"] = exc.phase
            report["error"] = str(exc)
        else:
            uv_executable = shutil.which("uv")
            if (
                uv_executable is None
                and (export_root / "pyproject.toml").is_file()
            ):
                report["failed_phase"] = "prepare_runtime"
                report["error"] = "uv executable not found"
            else:
                try:
                    python_executable = prepare_release_runtime(
                        export_root,
                        uv_executable or "uv",
                    )
                except ReleaseVerificationError as exc:
                    report["failed_phase"] = exc.phase
                    report["error"] = str(exc)
                else:
                    for gate in gates:
                        gate_report = _run_gate(
                            gate,
                            export_root,
                            timeout_seconds,
                            python_executable,
                        )
                        report["gates"].append(gate_report)
                        if not gate_report["passed"]:
                            report["failed_phase"] = gate.name
                            break
                    else:
                        report["passed"] = True

    report["temporary_export_removed"] = (
        export_root is None or not export_root.exists()
    )
    report["duration_ms"] = int((time.monotonic() - started) * 1000)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=900.0,
    )
    args = parser.parse_args(argv)
    report = verify_release_candidate(
        args.root,
        revision=args.revision,
        timeout_seconds=args.timeout_seconds,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
