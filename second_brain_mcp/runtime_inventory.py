"""Private-safe installed runtime inventory for later vulnerability correlation.

Only installed distribution names/versions and loaded application manifest hashes
are retained. Vault contents, environment, command arguments, hostnames, package
locations and direct-URL metadata never enter this report. Failures are represented
by fixed diagnostic codes, not exception messages. No provider calls are made.
"""
from __future__ import annotations

import hashlib
from importlib import metadata
import os
from pathlib import Path
import platform
import re
from typing import Any

from .release_identity import current_release_id
from .vault_support import SERVER_NAME, SERVER_VERSION


_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z')
_VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+!-]{0,199}\Z')


def runtime_inventory(root: Path) -> dict[str, Any]:
    """Describe this running package, using ``root`` only for release identity API."""
    diagnostics: set[str] = set()
    result: dict[str, Any] = {
        'server': {'name': SERVER_NAME, 'version': SERVER_VERSION},
        'python_version': platform.python_version(),
        'pid': os.getpid(),
        'os': {},
        'release_id': '',
        'dependencies': [],
        'manifest_sha256': {},
    }
    for key, probe in (('system', platform.system), ('release', platform.release), ('machine', platform.machine)):
        try:
            result['os'][key] = probe()[:200]
        except Exception:
            diagnostics.add('os_unavailable')
    try:
        result['release_id'] = current_release_id(root)
    except Exception:
        diagnostics.add('release_id_unavailable')

    dependencies: set[tuple[str, str]] = set()
    try:
        for distribution in metadata.distributions():
            try:
                name = distribution.metadata.get('Name', '')
                version = distribution.version
                if not isinstance(name, str) or not isinstance(version, str) or not _NAME.fullmatch(name) or not _VERSION.fullmatch(version):
                    diagnostics.add('dependency_metadata_invalid')
                    continue
                dependencies.add((name, version))
            except Exception:
                diagnostics.add('dependency_metadata_unavailable')
    except Exception:
        diagnostics.add('dependencies_unavailable')
    result['dependencies'] = [
        {'name': name, 'version': version}
        for name, version in sorted(dependencies, key=lambda item: (item[0].casefold(), item[1], item[0]))
    ]

    runtime_root = Path(__file__).resolve().parent.parent
    for name in ('uv.lock', 'pyproject.toml'):
        try:
            digest = hashlib.sha256()
            with (runtime_root / name).open('rb') as manifest:
                for chunk in iter(lambda: manifest.read(65536), b''):
                    digest.update(chunk)
            result['manifest_sha256'][name] = digest.hexdigest()
        except FileNotFoundError:
            pass
        except OSError:
            diagnostics.add(name + '_unavailable')
    result['diagnostics'] = sorted(diagnostics)
    return result
