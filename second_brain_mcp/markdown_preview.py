"""Read-only, local estimates of source projections for a Markdown folder."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import stat

from .backup_export import _directory, _fingerprint, _regular_file, _unchanged, checked_local_path
from .capture_service import PRIVACY_LEVELS
from .frontmatter import _frontmatter_parts, parse_frontmatter, strip_frontmatter
from .markdown import title
from .memory_paths import link_key, slugify
from .memory_validation import (
    MAX_SOURCE_CHARACTERS, classify_sources, clean_content, clean_title, validate_enum,
)
from .sensitive_material import SECRET, SENSITIVE_RE


MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_ENTRIES = 25_000
MAX_DEPTH = 48
MAX_LINKS = 100_000
_MARKDOWN = {".md", ".markdown"}
_CREDENTIAL_NAME = re.compile(
    r"(?:^|[^a-z0-9])(?:credentials?|secrets?|tokens?|passwords?|passphrases?|"
    r"keys?|(?:private|api|access|ssh)[ _-]?keys?|auth|oauth|netrc|id_(?:rsa|ed25519|ecdsa|dsa)|"
    r"client[ _-]?secrets?|service[ _-]?accounts?|"
    r"env|pem|p12|pfx|kdbx?|keystore|jks)(?:$|[^a-z0-9])", re.I,
)
_CREDENTIAL_TEXT = re.compile(
    r"""(?i)\b(?:bearer\s+\S+|authorization["']?\s*[:=]|(?:[\w-]{0,64}secret|access[_-]?key)["']?\s*[:=])"""
    r"|-----BEGIN ENCRYPTED PRIVATE KEY-----"
)
_WIKILINK = re.compile(r"(?<!\\)\[\[([^\[\]\r\n]+)\]\]")
_FENCE = re.compile(r"^ {0,3}([~]{3,}|[\x60]{3,})")


class PreviewLimit(ValueError):
    """A folder-wide limit was reached. No partial estimate is returned."""


@dataclass
class Budget:
    entries: int = 0
    size: int = 0
    links: int = 0


def _credentials(text):
    return SECRET.search(text) or SENSITIVE_RE.search(text) or _CREDENTIAL_TEXT.search(text)


def _excluded(name):
    if name.startswith("."):
        return "hidden"
    if not name.isprintable() or name.strip() != name or "\\" in name:
        return "invalid_names"
    if _CREDENTIAL_NAME.search(name) or _credentials(name):
        return "credentials"
    return None


def _walk(fd, prefix, budget, skipped):
    """Enumerate through pinned directories. Never open attachment contents."""
    names = []
    with os.scandir(fd) as entries:
        for entry in entries:
            budget.entries += 1
            if budget.entries > MAX_ENTRIES:
                raise PreviewLimit
            names.append(entry.name)
    for name in sorted(names):
        excluded = _excluded(name)
        if excluded:
            skipped[excluded] += 1
            continue
        path = prefix / name
        if len(str(path)) > 1024:
            raise PreviewLimit
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                skipped["symlinks"] += 1
            elif stat.S_ISDIR(info.st_mode):
                if len(path.parts) > MAX_DEPTH:
                    raise PreviewLimit
                child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                try:
                    if not os.path.samestat(info, os.fstat(child)):
                        raise OSError
                    yield from _walk(child, path, budget, skipped)
                finally:
                    os.close(child)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                skipped["special"] += 1
            elif path.suffix.casefold() not in _MARKDOWN:
                yield path, "attachment", None
            elif info.st_size > MAX_FILE_BYTES:
                yield path, "too_large", None
            else:
                yield path, "markdown", _read(fd, name, info, budget)
        except OSError:
            skipped["unreadable"] += 1


def _read(fd, name, info, budget):
    version = _fingerprint(info)
    try:
        with _regular_file(fd, name) as handle:
            if _fingerprint(os.fstat(handle.fileno())) != version:
                raise OSError
            data = handle.read(min(info.st_size, MAX_TOTAL_BYTES - budget.size) + 1)
            budget.size += len(data)
            if budget.size > MAX_TOTAL_BYTES:
                raise PreviewLimit
            _unchanged(handle, fd, name, version)
            if len(data) != info.st_size:
                raise OSError
            return data
    except PreviewLimit:
        raise
    except ValueError as exc:
        raise OSError from exc


def _header(text):
    """Accept only a narrow subset of the vault's flat, scalar header format."""
    opening = text.partition("\n")[0].strip()
    if opening not in ("---", "+++"):
        return {}, text, 0
    parts = _frontmatter_parts(text)
    fields = parse_frontmatter(text, strict=True)
    if not parts or fields is None or fields.keys() - {"title", "source_type", "privacy"}:
        raise ValueError
    raw = parts[1]
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        value = value.strip()
        if not sep or key not in fields or not value or value[0] in "'[]{}\x60,|>!&*%@#-?":
            raise ValueError
        if value.startswith('"'):
            if not isinstance(json.loads(value), str):
                raise ValueError
        elif " #" in value or ": " in value:
            raise ValueError
        if not fields[key].isprintable():
            raise ValueError
    fields["privacy"] = validate_enum(fields.get("privacy", "personal"), PRIVACY_LEVELS, "privacy")
    return fields, strip_frontmatter(text), raw.count("\n") + 3


def _prose(body, offset):
    """Keep heading and link examples in fenced code out of the proposed mapping."""
    fence = ""
    for number, line in enumerate(body.splitlines(), offset + 1):
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            continue
        marker = _FENCE.match(line)
        if marker:
            fence = marker[1]
            continue
        yield number, line


def _links(body, offset, budget):
    """Recognize simple wiki links without following a URL or opening any target."""
    for number, line in _prose(body, offset):
        line = re.sub(r"\x60[^\x60]*\x60", " ", line)
        for match in _WIKILINK.finditer(line):
            budget.links += 1
            if budget.links > MAX_LINKS:
                raise PreviewLimit
            ref = match[1].partition("|")[0].strip()
            target = ref.partition("#")[0].strip()
            if len(target) > 1024:
                raise PreviewLimit
            yield number, "#" if ref.startswith("#") else target


def _inspect(path, data, budget):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "invalid_text", None
    if _credentials(text):
        return "credentials", None
    if "\0" in text:
        return "invalid_text", None
    try:
        fields, body, offset = _header(text)
    except (ValueError, RecursionError):
        return "unsupported_frontmatter", None
    # JSON-quoted metadata can contain escapes absent from the original text.
    if any(_credentials(value) for value in fields.values()):
        return "credentials", None
    if len(body.strip()) > MAX_SOURCE_CHARACTERS:
        return "too_large", None
    try:
        classify_sources(source_paths=[path.as_posix()])
        name = fields.get("title")
        if name is None:
            name = title([line for _, line in _prose(body, offset)], path)
        if _credentials(name):
            return "credentials", None
        name = clean_title(name)
        source_type = clean_title(fields.get("source_type", "note")).lower()
        content = clean_content(body, max_characters=MAX_SOURCE_CHARACTERS)
    except ValueError:
        return "invalid_source", None
    return "eligible_markdown", {
        "source_path": path.as_posix(), "title": name, "privacy": fields.get("privacy", "personal"),
        "source_type": source_type, "digest": hashlib.sha256(content.encode()).digest(),
        "links": list(_links(body, offset, budget)),
    }


def _targets(notes, attachments):
    exact, general = defaultdict(set), defaultdict(set)
    for source in attachments:
        exact[link_key(source)].add(source)
        for value in (source, Path(source).name):
            general[link_key(value)].add(source)
    for note in notes:
        path = Path(note["source_path"])
        paths = (path.as_posix(), path.with_suffix("").as_posix())
        for value in paths:
            exact[link_key(value)].add(note["source_path"])
        for value in (*paths, path.name, path.stem, note["title"]):
            general[link_key(value)].add(note["source_path"])
    return exact, general


def _link_kind(target, source, targets, attachments):
    if target == "#":
        return "resolved"
    exact, general = targets
    index = exact if "/" in target else general
    if target.startswith(("./", "../")):
        target = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
    matches = index.get(link_key(target))
    if not matches:
        return "unresolved"
    if len(matches) > 1:
        return "ambiguous"
    return "attachment" if next(iter(matches)) in attachments else "resolved"


class Destinations:
    """Model available_path in an empty vault, reserving each proposed path once."""

    def __init__(self):
        self.taken = set()
        self.next_suffix = Counter()

    def reserve(self, folder, name):
        base = f"{folder}/YYYY-MM-DD-{slugify(name)}"
        while self.next_suffix[base] < 999:
            self.next_suffix[base] += 1
            n = self.next_suffix[base]
            candidate = base + (f"-{n}" if n > 1 else "") + ".md"
            if candidate not in self.taken:
                self.taken.add(candidate)
                return candidate
        raise PreviewLimit


def _report(notes, manual, attachments, skipped, details):
    titles = Counter(link_key(n["title"]) for n in notes)
    contents = Counter(n["digest"] for n in notes)
    targets = _targets(notes, attachments)
    counts = {
        "eligible_markdown": len(notes), "attachments": len(attachments),
        "duplicate_titles": sum(n > 1 for n in titles.values()),
        "duplicate_contents": sum(n > 1 for n in contents.values()),
        "unsupported_frontmatter": 0, "invalid_source": 0, "invalid_text": 0, "too_large": 0,
        "resolved_links": 0, "unresolved_links": 0, "ambiguous_links": 0, "attachment_links": 0,
    }
    for entry in manual:
        counts[entry["reason"]] += 1
    paths = Destinations()
    inbox = 0
    for note in notes:
        name = note["title"]
        sensitive = note["privacy"] == "sensitive"
        inbox += sensitive
        note["raw_path"] = paths.reserve("raw/inbox" if sensitive else "raw/sources", name)
        note["summary_path"] = paths.reserve("wiki/sources", name)
        issues, link_issues = set(), []
        if titles[link_key(name)] > 1:
            issues.add("duplicate_title")
        if contents[note.pop("digest")] > 1:
            issues.add("duplicate_content")
        for line, target in note.pop("links"):
            kind = _link_kind(target, note["source_path"], targets, attachments)
            counts[kind + "_links"] += 1
            if kind in {"ambiguous", "unresolved"}:
                issues.add(kind + "_link")
                link_issues.append({"line": line, "kind": kind})
        note.update(issues=sorted(issues), link_issues=link_issues)
    result = {
        "counts": counts, "skipped": skipped,
        "mapping": {"raw_sources": len(notes) - inbox, "raw_inbox": inbox, "source_summaries": len(notes)},
        "review": {"source_reviews": len(notes), "notes_with_issues": sum(bool(n["issues"]) for n in notes),
                   "manual_review": len(manual)},
    }
    if details:
        result.update(notes=notes, manual_review=manual)
    return result


def preview_folder(folder, *, details=False):
    """Return counts by default. Never open a destination vault or invoke an importer."""
    if not str(folder).strip():
        raise ValueError("folder unavailable")
    selected = checked_local_path(folder)
    if any(_excluded(part) for part in selected.parts[1:]):
        raise ValueError("folder unavailable")
    notes, manual, attachments = [], [], set()
    skipped = dict.fromkeys(("hidden", "symlinks", "special", "credentials", "unreadable", "invalid_names"), 0)
    budget = Budget()
    with _directory(selected) as fd:
        for path, kind, data in _walk(fd, Path(), budget, skipped):
            if kind == "attachment":
                attachments.add(path.as_posix())
                continue
            if kind == "markdown":
                kind, note = _inspect(path, data, budget)
            if kind == "eligible_markdown":
                notes.append(note)
            elif kind == "credentials":
                skipped[kind] += 1
            else:
                manual.append({"source_path": path.as_posix(), "reason": kind})
    return _report(notes, manual, attachments, skipped, details)
