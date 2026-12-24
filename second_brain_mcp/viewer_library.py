"""Folder and date navigation built solely from the current eligible snapshot."""
from calendar import month_name
from collections import defaultdict
from html import escape

from .viewer_page import _icon


_WINDOW = 32


def _branch(name, count, href, current, icon="folder", *, children="", expanded=False):
    active = ' aria-current="page"' if current else ""
    child_list = ""
    if children:
        label = "Subfolders of " if icon == "folder" else "Months of "
        child_list = f"""<details{" open" if expanded else ""}>
<summary aria-label="{label}{escape(name)}">{_icon("chevron-down")}</summary>
<ul>{children}</ul></details>"""
    return (f'<li><a class="branch" href="{href}"{active}>{_icon(icon)}'
            f'<bdi>{escape(name)}</bdi><span>{count}</span></a>{child_list}</li>')


def _folders(view, counts, target):
    # For a wide or deep hierarchy, show a window of the selected folder's
    # children. The path above it stays available even on the last window.
    tree = defaultdict(list)
    for path, count in counts.items():
        if path and (count or view.folder[:len(path)] == path):
            tree[path[:-1]].append(path)
    for children in tree.values():
        children.sort(key=lambda path: (path[-1].casefold(), path[-1]))

    def row(path, children=""):
        active = view.folder[:len(path)] == path
        return _branch(path[-1], counts[path], target(folder=path), path == view.folder,
                       children=children, expanded=active or len(counts) <= 10)

    def subtree(parent):
        return "".join(row(path, subtree(path)) for path in tree.get(parent, ()))

    content = _branch("All folders", counts[()], target(folder=()), not view.folder, "files")
    if len(counts) <= 80 and max(map(len, counts)) <= 4 and all(len(v) <= _WINDOW for v in tree.values()):
        return content + subtree(())

    children = tree.get(view.folder, [])
    start = min(view.offset or 0, max(0, (len(children) - 1) // _WINDOW * _WINDOW))
    entries = "".join(row(path) for path in children[start:start + _WINDOW])
    if len(children) > _WINDOW:
        links = []
        for i in range(0, len(children), _WINDOW):
            if i == start:
                continue
            first = escape(children[i][-1])
            last = escape(children[min(i + _WINDOW, len(children)) - 1][-1])
            links.append(f'<li><a href="{target(offset=i)}"><bdi>{first}</bdi> – <bdi>{last}</bdi></a></li>')
        label = f'{start + 1}–{min(start + _WINDOW, len(children))} of {len(children)} folders'
        entries = (f'<li class="ranges"><details><summary>{label}{_icon("chevron-down")}</summary>'
                   f'<ul>{"".join(links)}</ul></details></li>' + entries)
    if view.folder:
        entries = row(view.folder, entries)
        if len(view.folder) > 1:
            entries = row(view.folder[:-1], entries)
    return content + entries


def _periods(view, counts, target):
    def row(key, name, children=""):
        return _branch(name, counts[key], target(period=key), key == view.period, "calendar-days",
                       children=children, expanded=view.period.startswith(key) or len(counts) <= 15)

    rows = [row("", "All dates")]
    years = defaultdict(list)
    for key in sorted(counts, reverse=True):
        if "-" in key and (counts[key] or key == view.period):
            years[key[:4]].append(row(key, month_name[int(key[5:])]))
        elif len(key) == 4 and (counts[key] or view.period.startswith(key)):
            rows.append(row(key, key, "".join(years[key])))
    if counts.get("undated") or view.period == "undated":
        rows.append(row("undated", "Undated"))
    return "".join(rows)


def library(view, found, target):
    # Choosing a folder range should keep the small-screen panel open.
    reopen = " data-reopen" if view.offset is not None and view.page == 1 and not view.focus else ""
    return f"""<button class="toggle-nav" type="button" aria-controls="library" aria-expanded="false" hidden>
  {_icon("folder")}Folders &amp; dates{_icon("chevron-down")}
</button>
<div class="library" id="library"{reopen}>
  <nav class="folders" aria-label="Folders">
    <h2>Folders</h2><ul>{_folders(view, found["folders"], target)}</ul>
  </nav>
  <nav class="dates" aria-label="Created">
    <h2>Created</h2><ul>{_periods(view, found["periods"], target)}</ul>
  </nav>
</div>"""


def breadcrumbs(view, target):
    parts = []
    for i, name in enumerate(("All pages", *view.folder)):
        if i == len(view.folder):
            parts.append(f'<bdi aria-current="page">{escape(name)}</bdi>')
        else:
            parts.append(f'<a href="{target(folder=view.folder[:i])}"><bdi>{escape(name)}</bdi></a>')
    trail = _icon("chevron-down").join(parts)
    if view.period:
        date = view.period.capitalize()
        if "-" in date:
            date = f"{month_name[int(date[5:])]} {date[:4]}"
        trail += (f'<a class="period" href="{target(period="")}" aria-label="Remove {date} filter">'
                  f'{_icon("calendar-days")}{date}<span aria-hidden="true">×</span></a>')
    return f'<nav class="crumbs" aria-label="Breadcrumb">{trail}</nav>'


def pagination(base, page, pages, target):
    if pages <= 1:
        return ""
    prev = f'<a rel="prev" href="{target(page=page-1)}">Previous</a>' if page > 1 else ""
    nxt = f'<a rel="next" href="{target(page=page+1)}">Next</a>' if page < pages else ""
    numbers = []
    if pages > 2:
        last = 0
        for n in sorted({1, max(1, page - 1), page, min(pages, page + 1), pages}):
            if n > last + 1:
                numbers.append('<span aria-hidden="true">…</span>')
            if n == page:
                numbers.append(f'<strong aria-current="page">{n}</strong>')
            else:
                numbers.append(f'<a href="{target(page=n)}" aria-label="Page {n}">{n}</a>')
            last = n
    jump = ""
    if pages > 7:
        # Pin this render's revision even if another tab refreshes the same URL.
        key = target(page=page).removeprefix(base + "?v=")
        jump = f"""<form method="post" action="{base}search" class="jump">
<input type="hidden" name="view" value="{key}">
<label>Jump to page <input type="number" name="page" min="1" max="{pages}" inputmode="numeric" required></label>
<button type="submit">Go</button></form>"""
    return f"""<nav class="pager" aria-label="Results pages">
<div>{prev}</div><span>Page {page} of {pages}</span><div>{nxt}</div>
{f'<div class="numbers">{"".join(numbers)}</div>' if numbers else ""}{jump}</nav>"""
