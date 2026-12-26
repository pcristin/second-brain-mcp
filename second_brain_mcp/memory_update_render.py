"""Update rendering and content-bound replay checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from .frontmatter import _frontmatter_parts, parse_frontmatter, yaml_scalar
from .memory_paths import slugify


def _encode_path_list(paths: list[str]) -> str:
    return json.dumps(_unique_paths(paths), ensure_ascii=False)


def _unique_paths(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(path for path in paths if path))


def _replacement_path(first_path: str, effective_at: str, title: str, operation_id: str) -> str:
    # A dot separates the new namespace from every legacy slug-prefix filename.
    suffix = hashlib.sha256(operation_id.encode("ascii")).hexdigest()
    return (Path(first_path).parent / f"{effective_at[:10]}-{slugify(title)}.{suffix}.md").as_posix()


def _update_intent_sha256(
    *,
    operation_id: str,
    previous_paths: list[str],
    expected_hashes: dict[str, str],
    title: str,
    content: str,
    reason: str,
    scope: str,
    effective_at: str,
    allow_cross_scope: bool,
    progress: dict | None = None,
    approved_project_id: str = "",
) -> str:
    intent = {
        "operation_id": operation_id,
        "previous_paths": previous_paths,
        "expected_hashes": {path: expected_hashes[path] for path in previous_paths},
        "title": title,
        "content": content,
        "reason": reason,
        "scope": scope,
        "effective_at": effective_at,
        "allow_cross_scope": allow_cross_scope,
    }
    if approved_project_id:
        intent["approved_project_id"] = approved_project_id
    if progress:  # Existing operations must continue to replay with their original digest.
        intent["progress"] = progress
    encoded = json.dumps(intent, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _replay_existing_update(
    root: Path,
    *,
    operation_id: str,
    previous_paths: list[str],
    expected_hashes: dict[str, str],
    new_path: str,
    legacy_path: str,
    intent_sha256: str,
    legacy_intent_sha256: str | None,
    read_manifest,
    read_history_bytes,
    FileChange,
    apply_operation,
) -> dict[str, object] | None:
    manifest = read_manifest(root, operation_id)
    if manifest is None:
        return None
    entries = manifest.get("changes", [])
    # Committed updates keep the destination recorded by their original release.
    if entries and entries[-1].get("path") == legacy_path:
        new_path = legacy_path
    expected_paths = [*previous_paths, new_path]
    if manifest.get("kind") != "update" or [item.get("path") for item in entries] != expected_paths:
        return _update_reuse_conflict(operation_id, expected_paths)
    metadata = manifest.get("metadata", {})
    # Old servers omitted the grant ID. Confirm the exact old request only
    # against an unversioned manifest, never against a new unrestricted write.
    legacy = (legacy_intent_sha256 is not None and "intent_version" not in metadata
              and metadata.get("intent_sha256") == legacy_intent_sha256)
    if metadata.get("intent_sha256") != intent_sha256 and not legacy:
        return _update_reuse_conflict(operation_id, expected_paths)
    for path in previous_paths:
        entry = next(item for item in entries if item.get("path") == path)
        if not entry.get("before_exists") or expected_hashes.get(path) != entry.get("before_sha256"):
            return _update_reuse_conflict(operation_id, expected_paths)
    if entries[-1].get("before_exists"):
        return _update_reuse_conflict(operation_id, expected_paths)
    changes = []
    for entry in entries:
        after = read_history_bytes(
            root,
            str(entry.get("after_blob", "")),
            str(entry.get("after_sha256", "")),
        )
        changes.append(
            FileChange(
                str(entry["path"]),
                str(entry["before_sha256"]) if entry["before_exists"] else None,
                after,
            )
        )
    result = apply_operation(
        root,
        operation_id=operation_id,
        kind="update",
        changes=changes,
        metadata=metadata,
        _replay_only=True,
    )
    return {**result, "path": new_path, "previous_paths": previous_paths}


def _update_reuse_conflict(operation_id: str, paths: list[str]) -> dict[str, object]:
    return {
        "operation_id": operation_id,
        "outcome": "conflict",
        "changed_paths": [],
        "commit": None,
        "conflicts": [
            {"path": path, "reason": "operation_id_reused"} for path in paths
        ],
    }


def _update_predecessor_frontmatter(
    text: str,
    *,
    valid_until: str,
    superseded_by: list[str],
) -> str:
    parts = _frontmatter_parts(text)
    if parts is None:
        raise ValueError("predecessor page requires valid frontmatter")
    opening, metadata_text, suffix, newline = parts
    fields = {"valid_until", "superseded_by"}
    lines = metadata_text.splitlines()
    rendered: list[str] = []
    dropping = False
    for line in lines:
        if line and not line[0].isspace() and ":" in line:
            key = line.split(":", 1)[0].strip()
            dropping = key in fields
            if dropping:
                continue
        elif dropping:
            continue
        rendered.append(line)
    rendered.extend(
        [
            f"valid_until: {yaml_scalar(valid_until)}",
            f"superseded_by: {_encode_path_list(superseded_by)}",
        ]
    )
    return opening + newline.join(rendered) + suffix


# Only these fields are owned by a successor operation. All other metadata,
# including absent/unknown provenance and extension fields, remains source data.
_SUCCESSOR_FIELDS = {"title", "created", "updated", "scope", "valid_from",
                     "valid_until", "supersedes", "superseded_by"}


def _inherited_metadata(text: str) -> dict[str, str]:
    """Retain complete top-level blocks, without flattening lists or YAML values."""
    import re

    parts = _frontmatter_parts(text)
    if parts is None:
        raise ValueError("predecessor page requires valid frontmatter metadata")
    blocks: dict[str, list[str]] = {}
    current = None
    for line in parts[1].splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):", line)
        if match:
            current = match.group(1)
            if current in blocks:
                raise ValueError("duplicate predecessor metadata field")
            blocks[current] = [line]
        elif current is not None:
            blocks[current].append(line)
        elif line.strip() and not line.lstrip().startswith("#"):
            raise ValueError("invalid predecessor metadata")
    inherited = {key: "\n".join(lines) for key, lines in blocks.items()
                 if key not in _SUCCESSOR_FIELDS}
    # The shared reader accepts indented fields. Never drop effective metadata
    # just because a raw block parser attached it to an operation-owned field.
    expected = {key: value for key, value in (parse_frontmatter(text) or {}).items()
                if key not in _SUCCESSOR_FIELDS}
    retained = parse_frontmatter("---\n" + "\n".join(inherited.values()) + "\n---\n") or {}
    if retained != expected:
        raise ValueError("ambiguous predecessor metadata cannot be preserved")
    return inherited


def _render_replacement_page(
    *, title: str, inherited: dict[str, str], scope: str, effective_at: str,
    valid_until: str, previous_paths: list[str], content: str, created: str,
) -> str:
    retained = "\n".join(inherited.values())
    return (
        "---\n"
        f"title: {yaml_scalar(title)}\n"
        f"{retained}\n"
        f"created: {created}\n"
        f"updated: {created}\n"
        f"scope: {yaml_scalar(scope)}\n"
        f"valid_from: {yaml_scalar(effective_at)}\n"
        f"valid_until: {yaml_scalar(valid_until)}\n"
        f"supersedes: {_encode_path_list(previous_paths)}\n"
        "superseded_by: []\n"
        "---\n\n"
        f"# {title}\n\n{content.rstrip()}\n"
    )
