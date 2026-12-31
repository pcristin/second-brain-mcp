"""Local, single-owner wiki reads without server startup, locks or derived state."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from itertools import groupby
import os
from pathlib import Path
import re
import stat
import unicodedata

from .backup_export import _directory, _fingerprint, _regular_file, _unchanged
from .frontmatter import parse_frontmatter, strip_frontmatter
from .memory_capture import PAGE_TYPES, STATUSES
from .memory_paths import infer_page_type, link_key, parse_date_prefix
from .memory_validation import clean_title
from .page_evidence import validate_options
from .sensitive_material import RESTRICTED_LINE, SECRET, SENSITIVE_RE
from .trust_policy import PROTECTED_TYPES, TrustZone, trust_zone_for_path
from .viewer_history import DecisionHistory, decision_fields
from .viewer_markdown import first_paragraph


MAX_PAGE_BYTES = 1024 * 1024
_LINK = re.compile(r"!?\[\[([^\[\]\n]*)\]\]|!?\[[^\[\]\n]*\]\(([^()\n]*)\)")


@dataclass(frozen=True)
class _Page:
    reference: dict[str, str]
    body: str
    version: tuple
    scope: str
    decision: dict | None = None


def _eligible(path: str, text: str, meta: dict[str, str], scopes: tuple[str, ...]) -> bool:
    if meta.get("privacy", "").casefold() not in {"public", "personal"}:
        return False
    if meta.get("scope", "global") not in scopes or meta.get("retracted_at"):
        return False
    if meta.get("review_required", "false").casefold() != "false":
        return False
    # Generated navigation can repeat private titles from other scopes.
    if (meta.get("storage_managed") in {"project-hub-v1", "journal-index-v1"}
            or meta.get("storage_catalog_split")):
        return False
    inferred = infer_page_type(path)
    kind = meta.get("type", inferred)
    if kind not in PAGE_TYPES or kind in PROTECTED_TYPES or inferred in PROTECTED_TYPES:
        return False
    if meta.get("status", "unknown") not in STATUSES:
        return False
    if "trust_zone" in meta and meta["trust_zone"].casefold() not in TrustZone:
        return False
    zone = trust_zone_for_path(path, meta)
    if zone not in {TrustZone.CANONICAL, TrustZone.REVIEWED}:
        return False
    if kind == "source" and zone != TrustZone.REVIEWED:
        return False
    return not (RESTRICTED_LINE.search(text) or SECRET.search(text) or SENSITIVE_RE.search(text))


def _read(directory: int, path: Path, scopes: tuple[str, ...]) -> _Page | None:
    name = path.name
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_PAGE_BYTES:
        return None
    version = _fingerprint(info)
    with _regular_file(directory, name) as handle:
        opened = os.fstat(handle.fileno())
        if opened.st_nlink != 1 or _fingerprint(opened) != version:
            return None
        raw = handle.read(info.st_size + 1)
        if len(raw) != info.st_size:
            return None
        _unchanged(handle, directory, name, version)

    # Policy, citation identity and displayed text all come from these same bytes.
    relative = path.as_posix()
    text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    meta = parse_frontmatter(text, strict=True)
    if not meta or not _eligible(relative, text, meta, scopes):
        return None
    title = clean_title(_LINK.sub("", meta.get("title", "")).strip() or path.stem)
    if SECRET.search(title):
        return None
    created = meta.get("created", "")
    kind = meta.get("type") or infer_page_type(relative)
    fields = decision_fields(text, meta, trust_zone_for_path(relative, meta)) if kind == "decision" else None
    return _Page({
        "path": relative,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "title": title,
        "page_type": kind,
        "status": meta.get("status", "unknown"),
        "created": created if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created) else parse_date_prefix(name),
    }, strip_frontmatter(text), version, meta.get("scope", "global"), fields)


def _scan(root: Path, scopes: tuple[str, ...]) -> dict[str, _Page]:
    # Paths supplied by the caller never become filesystem operations.
    pages = {}
    try:
        with _directory(root / "wiki") as wiki:
            for folder, dirs, files, directory in os.fwalk(".", dir_fd=wiki, follow_symlinks=False):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d.casefold() not in {"raw", "reviews"}]
                for name in files:
                    if (not name.endswith(".md") or name.startswith(".")
                            or name.casefold() in {"index.md", "log.md"}):
                        continue
                    path = Path("wiki", folder, name)
                    relative = path.as_posix()
                    if ("\\" in relative or not relative.isprintable()
                            or SECRET.search(relative) or SENSITIVE_RE.search(relative)):
                        continue
                    try:
                        page = _read(directory, path, scopes)
                    except (OSError, ValueError, RecursionError):
                        continue
                    if page:
                        pages[relative] = page
    except (OSError, ValueError):
        raise ValueError("wiki_unavailable") from None
    return dict(sorted(pages.items()))


@contextmanager
def _snapshot(root: Path, scopes: tuple[str, ...]):
    pages = _scan(root, scopes)
    yield pages
    # Validate after building the response. Even a page used only to resolve a
    # link may have been replaced or hidden since the initial directory walk.
    try:
        for folder, paths in groupby(pages, key=os.path.dirname):
            with _directory(root / folder) as directory:
                for path in paths:
                    info = os.stat(os.path.basename(path), dir_fd=directory, follow_symlinks=False)
                    if info.st_nlink != 1 or _fingerprint(info) != pages[path].version:
                        raise ValueError("page_unavailable")
    except OSError:
        raise ValueError("page_unavailable") from None


def _plain(text: str) -> str:
    return unicodedata.normalize("NFC", " ".join(text.split()))


def _key(text, browse):
    return _plain(text).casefold() if browse else link_key(text)


def _targets(pages: dict[str, _Page], browse=False) -> dict[str, list[str]]:
    """Index each visible path once per alias, preserving path order."""
    targets = {}
    for path, page in pages.items():
        short = path.removeprefix("wiki/")
        aliases = (path, short, path.removesuffix(".md"), short.removesuffix(".md"),
                   Path(path).stem, page.reference["title"])
        for key in {_key(alias, browse) for alias in aliases}:
            targets.setdefault(key, []).append(path)
    return targets


@dataclass(frozen=True)
class _Projection:
    content: str
    links: set[str]
    choices: list[list[str]]
    unresolved: int


def _project(page: _Page, pages: dict[str, _Page], targets: dict[str, list[str]],
             browse: bool = False, mentions=None) -> _Projection:
    """Use visible titles in place of link markup, ignoring untrusted labels."""
    links, choices, unresolved = set(), {}, 0
    delta = 0

    def replace(match):
        nonlocal unresolved, delta
        target = match[1] if match[1] is not None else match[2]
        key = _key(target.split("|", 1)[0].split("#", 1)[0], browse)
        matches = targets.get(key)
        if not matches:
            unresolved += 1
            label, destination = ("Unavailable link" if browse else ""), None
        elif len(matches) > 1:
            if not browse:
                return ""
            if key not in choices:
                titles = {pages[path].reference["title"] for path in matches}
                name = titles.pop() if len(titles) == 1 else "Choose a page"
                choices[key] = (len(choices), matches, f"{name} ({len(matches)} matches)")
            destination, _, label = choices[key]
        else:
            destination, = matches
            links.add(destination)
            label = pages[destination].reference["title"]
        if mentions is not None:
            # Keep exact spans in the projected text. Never guess links by
            # looking for matching words in ordinary prose.
            start = match.start() + delta
            if destination is not None:
                mentions.append((start, start + len(label), destination))
            delta += len(label) - len(match[0])
        return label

    body = _LINK.sub(replace, page.body)
    if not browse:
        body = re.sub(r"(?m)^Related:[ ,\t]*\n\n?", "", body)
    return _Projection(body, links, [group for _, group, _ in choices.values()], unresolved)


def _open_page(root, scopes, path, expected_content_sha256, *, browse=False, as_of="", expected_revision=""):
    validate_options(False, expected_content_sha256)
    if not expected_content_sha256:
        raise ValueError("invalid_expected_content_sha256")
    with _snapshot(root, scopes) as pages:
        if not isinstance(path, str) or path not in pages:
            raise ValueError("page_unavailable")
        page = pages[path]
        if page.reference["content_sha256"] != expected_content_sha256:
            raise ValueError("source_changed")
        targets = _targets(pages, browse)
        mentions = [] if browse else None
        projected = _project(page, pages, targets, browse, mentions)

        def reference(key):
            target = pages[key]
            return {**target.reference, "scope": target.scope} if browse else target.reference

        result = {
            **reference(path), "content": projected.content,
            "links": [reference(key) for key in sorted(projected.links)],
            "backlinks": [reference(key) for key, other in pages.items()
                          if key != path and path in _project(other, pages, targets, browse).links],
        }
        if browse:
            result["mentions"] = mentions
            result["choices"] = [[reference(key) for key in group] for group in projected.choices]
            result["unresolved"] = projected.unresolved
            if page.decision:
                history = DecisionHistory(pages).describe(path, as_of)
                if expected_revision and history["revision"] != expected_revision:
                    raise ValueError("source_changed")
                if choice := history["choice"]:
                    spans = []
                    text = _project(pages[choice["path"]], pages, targets, True, spans).content
                    history["excerpt"] = first_paragraph(text, title=choice["title"], mentions=spans)
                result["decision"] = history
        elif page.decision and (page.decision["valid_from"] or page.decision["valid_until"]):
            # The single-citation viewer can show this file's explicit dates.
            # Never infer a date or reveal a successor from another page here.
            info = DecisionHistory({path: page}).describe(path)
            result["validity"] = {key: info[key] for key in ("status", "valid_from", "valid_until")}
            if info["status"] == "current":
                result["validity"]["status"] = page.reference["status"]
        return result


@dataclass(frozen=True)
class WikiReader:
    root: Path
    scope: str = "global"

    def __post_init__(self):
        if not isinstance(self.scope, str) or not self.scope.strip():
            raise ValueError("invalid_scope")

    def search(self, query: str = "") -> dict:
        """List or search the selected scope. Count only matching visible pages."""
        with _snapshot(self.root, (self.scope,)) as pages:
            term = query.strip().casefold()
            targets = _targets(pages) if term else {}
            items = [page.reference for page in pages.values()
                     if term in page.reference["title"].casefold()
                     or term in _project(page, pages, targets).content.casefold()]
            return {"total": len(items), "items": items}

    def open_page(self, path: str, *, expected_content_sha256: str) -> dict:
        """Open an exact citation, checking visibility again even for a valid pin."""
        return _open_page(self.root, (self.scope,), path, expected_content_sha256)
