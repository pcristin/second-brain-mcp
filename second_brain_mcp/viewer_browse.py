"""Server-rendered search results and wiki navigation."""
from html import escape
import re

from .viewer_index import PAGE_SIZE
from .viewer_page import _FOCUS_TAG, _created, _icon, _layout, citation
from .wiki_reader import _plain


def _select(name, label, options, selected):
    choices = [f'<option value="">All {label.lower()}s</option>']
    for value in options:
        active = " selected" if value == selected else ""
        display = value.capitalize() if name == "kind" else value
        choices.append(f'<option value="{escape(value)}"{active}>{escape(display)}</option>')
    return f'<label>{label}<select name="{name}">{"".join(choices)}</select></label>'


def _highlight(text, query):
    text = _plain(text)
    term = _plain(query).casefold()
    if not term:
        return escape(text)
    # One original letter may occupy multiple folded positions (ß → ss).
    # Escape whole slices so matches never split an HTML entity.
    offsets = [i for i, char in enumerate(text) for _ in char.casefold()]
    parts, cursor = [], 0
    for match in re.finditer(re.escape(term), text.casefold()):
        start = max(cursor, offsets[match.start()])
        end = offsets[match.end() - 1] + 1
        if end > start:
            parts.append(escape(text[cursor:start]))
            parts.append(f"<mark>{escape(text[start:end])}</mark>")
            cursor = end
    parts.append(escape(text[cursor:]))
    return "".join(parts)


def _result(row, view, url):
    focus = " autofocus" if row["path"] == view.focus else ""
    return f"""<li>
  <div class="stamp">
    <span>{_icon("file-text")}{escape(row["page_type"].capitalize())}</span>
    <bdi>{escape(row["scope"])}</bdi>
  </div>
  <div class="summary">
    <h2 dir="auto"><a href="{url}"{focus}>{_highlight(row["title"], view.query)}</a></h2>
    <p dir="auto">{_highlight(row["snippet"], view.query)}</p>
    <div class="location">{_created(row["created"])}<code>{escape(row["path"])}</code></div>
  </div>
  {_icon("arrow-right")}
</li>"""


def results(base, scopes, view, found, link, paginate):
    page, pages, total = found["page"], found["pages"], found["total"]
    kinds = list(found["types"])
    if view.kind and view.kind not in kinds:
        kinds.append(view.kind)
    clear = f'<a href="{base}">Clear filters</a>' if view.query or view.scope or view.kind else ""
    form = f"""<div class="cover">
  <div class="wrap finder">
    {_icon("network")}
    <h1>Search the wiki</h1>
    <form role="search" method="post" action="{base}search" autocomplete="off">
      <label>Search titles and text
        <input type="search" name="query" maxlength="160" spellcheck="false"
               autocapitalize="none" value="{escape(view.query)}" dir="auto">
      </label>
      {_select("scope", "Scope", scopes, view.scope)}
      {_select("kind", "Type", kinds, view.kind)}
      <button type="submit">Search {_icon("arrow-right")}</button>
    </form>
  </div>
</div>"""
    if not total:
        tip = ("Try fewer words or choose a different scope or type." if clear
               else "Check that the selected scopes contain pages the viewer can read.")
        body = f'<div class="empty"><h2>No pages found</h2><p>{tip}</p>{clear}</div>'
    else:
        start = (page - 1) * PAGE_SIZE + 1
        count = f'{total} page{"s" if total != 1 else ""}'
        if pages > 1:
            count = f'{start}–{start + len(found["items"]) - 1} of {count}'
        rows = "".join(_result(row, view, link(row)) for row in found["items"])
        body = f"""<div class="count"><strong>{count}</strong>{clear}</div>
<ol class="results" data-list="{view.list_id}" start="{start}">{rows}</ol>{_FOCUS_TAG}"""
        if pages > 1:
            prev = f'<a rel="prev" href="{paginate(page - 1)}">Previous</a>' if page > 1 else ""
            nxt = f'<a rel="next" href="{paginate(page + 1)}">Next</a>' if page < pages else ""
            body += f"""<nav class="pager" aria-label="Results pages">
  <div>{prev}</div><span>Page {page} of {pages}</span><div>{nxt}</div>
</nav>"""
    return _layout(form + f'<div class="wrap listing">{body}</div>', reading=True, sign_out=True, base=base)


def browse_page(base, page, back, link):
    urls = {}

    def url(ref):
        if ref["path"] not in urls:
            urls[ref["path"]] = link(ref)
        return urls[ref["path"]]

    def group(css, label, refs, anchor=""):
        if not refs:
            return ""
        entries = "".join(
            f'<li><a href="{url(ref)}"><bdi>{escape(ref["title"])}</bdi>'
            f'<span>{escape(ref["scope"])} · {escape(ref["path"])}</span></a></li>'
            for ref in refs)
        return f'<section class="related {css}"{anchor}><h2>{label}</h2><ul>{entries}</ul></section>'

    # A reciprocal link already has a path and scope in the backlinks list.
    incoming = {ref["path"] for ref in page["backlinks"]}
    related = group("links", "Linked pages", [ref for ref in page["links"] if ref["path"] not in incoming])
    for i, choices in enumerate(page["choices"]):
        related += group("choices", "Choose a matching page", choices, f' id="choices-{i}" tabindex="-1"')
    related += group("backlinks", "Links to this page", page["backlinks"])
    links = [(start, end, urls[key] if isinstance(key, str) else f"#choices-{key}")
             for start, end, key in page["mentions"]]
    return citation(page, hosted=True, base=base, back=back, related=related, links=links)


def recovery(base, title, text, back=""):
    target = back or base
    label = "Back to results" if back else "Search the wiki"
    return _layout(f"""<section class="panel">
<div class="cover">{_icon("network")}</div>
<div class="prompt"><h1>{title}</h1><p>{text}</p><a href="{target}">{label}</a></div>
</section>""", sign_out=True, base=base)
