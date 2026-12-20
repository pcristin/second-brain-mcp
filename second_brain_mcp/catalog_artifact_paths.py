"""Reject artifact aliases before requests, vault changes or recovery writes."""
from pathlib import Path
import os
from .runtime_config import vault_root

PROTECTED=('wiki','raw','reviews','.second-brain-state','.second-brain-cache','.git')


def validate_artifact_paths(*,root=None,inputs=(),outputs=(),directories=()):
    inputs=[Path(p).resolve() for p in inputs if p is not None]
    outputs=[Path(p).resolve() for p in outputs if p is not None]
    directories=[Path(p).resolve() for p in directories if p is not None]
    writable=outputs+directories
    for path in writable:
        if path.exists() and path.is_file() and path.stat().st_nlink>1:raise ValueError('hardlinked_artifact')
    directory_inputs={p for p in inputs if p.is_dir()}
    roots={vault_root().resolve()}
    if root is not None:roots.add(Path(root).resolve())
    for root in roots:
        for path in writable:
            if path==root or any(path.is_relative_to(root/name) for name in PROTECTED):
                raise ValueError('artifact_overlaps_vault_source_or_state')
    values=inputs+writable
    for i,left in enumerate(values):
        for right in values[i+1:]:
            if (left==right or (left.exists() and right.exists() and os.path.samefile(left,right))
                or ((left in directories or left in directory_inputs) and right.is_relative_to(left))
                or ((right in directories or right in directory_inputs) and left.is_relative_to(right))):
                raise ValueError('artifact_path_collision')
