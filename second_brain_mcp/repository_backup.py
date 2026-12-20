"""Self-contained Git recovery artifacts for independently released code and data."""

import json
from pathlib import Path
import subprocess


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ['git', '-C', str(root), *args], capture_output=True, text=True,
        timeout=300, check=False,
    )
    if result.returncode:
        # Git diagnostics can contain remote URLs; never forward them to receipts.
        raise ValueError('repository recovery artifact operation failed')
    return result.stdout.strip()


def repository_entries(vault_root, application_root, workspace):
    """Return archive entries after verifying both complete HEAD histories.

    Caller holds the vault transaction lock. Application releases must be clean;
    uncommitted vault content is independently preserved by the knowledge snapshot.
    Only reachable committed objects are exported, never Git config or credentials.
    """
    vault, app, work = map(Path, (vault_root, application_root, workspace))
    if _git(app, 'status', '--porcelain', '--untracked-files=all'):
        raise ValueError('application repository must be clean before backup')
    provenance = {'version': 1}
    entries = []
    for kind, root in (('application', app), ('memories', vault)):
        commit = _git(root, 'rev-parse', '--verify', 'HEAD^{commit}')
        bundle = work / f'{kind}.bundle'
        _git(root, 'bundle', 'create', str(bundle), 'HEAD')
        check = work / f'{kind}-verification.git'
        _git(work, 'init', '--bare', str(check))
        _git(check, 'bundle', 'verify', str(bundle))
        _git(check, 'fetch', str(bundle), 'HEAD')
        if _git(check, 'rev-parse', 'FETCH_HEAD') != commit:
            raise ValueError('repository changed during recovery snapshot')
        _git(check, 'fsck', '--full', '--strict')
        if _git(root, 'rev-parse', 'HEAD') != commit:
            raise ValueError('repository changed during recovery snapshot')
        provenance[kind] = {
            'commit': commit, 'bundle': f'recovery/{kind}.bundle',
            'working_tree_changes': bool(_git(root, 'status', '--porcelain',
                '--untracked-files=all' if kind == 'application' else '--untracked-files=no')),
        }
        entries.append((f'recovery/{kind}.bundle', bundle))
    if provenance['application']['working_tree_changes']:
        raise ValueError('application repository must remain clean during backup')
    metadata = work / 'repositories.json'
    metadata.write_text(json.dumps(provenance, indent=2) + '\n')
    entries.append(('recovery/repositories.json', metadata))
    return entries
