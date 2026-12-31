"""Server-rendered search results and wiki navigation."""
from html import escape
import re

from .viewer_index import PAGE_SIZE
from .viewer_library import breadcrumbs, library, pagination
from .viewer_page import _FOCUS_TAG, _created, _icon, _layout, citation
from .wiki_reader import _plain


def _select(name, label, options, selected):
    choices = [f'<option value="">All {label.lower()}s</option>']
    for value in options:
        active = " selected" if value == selected else ""
        display = value.capitalize() if name == "kind" else value
        choices.append(f'<option value="{escape(value)}"{active}>{escape(display)}</option>')
    return (f'<label>{label}<span class="select-control">'
            f'<select name="{name}">{"".join(choices)}</select>{_icon("chevron-down")}</span></label>')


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


def _result(row, view, url, number):
    focus = " autofocus" if row["path"] == view.focus else ""
    excerpt = f'<p dir="auto">{_highlight(row["snippet"], view.query)}</p>' if view.query else ""
    state = row.get("decision_status")
    badge = f'<strong class="edition">{escape(state.capitalize())}</strong>' if state else ""
    return f"""<li>
  {_icon("file-text")}
  <div class="summary">
    <h2 dir="auto"><a href="{url}" aria-describedby="path-{number}"{focus}>{_highlight(row["title"], view.query)}</a></h2>
    {excerpt}
    <div class="location"><span>{escape(row["page_type"].capitalize())}</span>{badge}
      <bdi>{escape(row["scope"])}</bdi>{_created(row["created"])}<code id="path-{number}">{escape(row["path"])}</code></div>
  </div>
  {_icon("arrow-right")}
</li>"""


def results(base, scopes, view, found, link, target, key):
    page, pages, total = found["page"], found["pages"], found["total"]
    kinds = list(found["types"])
    if view.kind and view.kind not in kinds:
        kinds.append(view.kind)
    clear = ""
    if view.query or view.scope or view.kind or view.period:
        href = target(query="", scope="", kind="", period="") if view.folder else base
        clear = f'<a href="{href}">Clear filters</a>'
    label = "Search titles and text" if not view.folder else "Search in this folder"
    form = f"""<div class="cover">
  <div class="wrap finder">
    {_icon("network")}
    <h1>Explore the wiki</h1>
    <form role="search" method="post" action="{base}search" autocomplete="off">
      <label>{label}
        <input type="search" name="query" maxlength="160" spellcheck="false"
               autocapitalize="none" value="{escape(view.query)}" dir="auto">
      </label>
      {_select("scope", "Scope", scopes, view.scope)}
      {_select("kind", "Type", kinds, view.kind)}
      <button type="submit">Search {_icon("arrow-right")}</button>
      <input type="hidden" name="view" value="{key}">
    </form>
  </div>
</div>"""
    head = breadcrumbs(view, target)
    if not total:
        tip = ("Try fewer words or remove a filter." if clear
               else "Check that the selected scopes contain pages the viewer can read.")
        body = f'<div id="results" tabindex="-1" class="empty"><h2>No pages found</h2><p>{tip}</p>{clear}</div>'
    else:
        start = (page - 1) * PAGE_SIZE + 1
        count = f'{total} page{"s" if total != 1 else ""}'
        if pages > 1:
            count = f'{start}–{start + len(found["items"]) - 1} of {count}'
        rows = "".join(_result(row, view, link(row), i) for i, row in enumerate(found["items"], start))
        head += f'<div class="count">{count}{clear}</div>'
        body = f"""<ol id="results" tabindex="-1" class="results" data-list="{view.list_id}" start="{start}">
{rows}</ol>{pagination(base, page, pages, target)}"""
    listing = f"""<div class="wrap listing">
<a class="skip" href="#results">Skip to results</a>
{library(view, found, target)}
<div class="collection"><div class="trail">{head}</div>{body}</div>
</div>{_FOCUS_TAG}"""
    return _layout(form + listing, reading=True, sign_out=True, base=base)


_PROBLEMS = {
    "missing": "Missing effective dates. The creation date does not establish when a decision applied.",
    "invalid": "Invalid effective dates. Check the source metadata.",
    "mismatch": "The effective dates of the two versions disagree.",
    "ambiguous": "Multiple versions could apply. There is no unique replacement.",
    "cycle": "The replacement links form a cycle.",
    "limit": "Too many linked decisions to check this history.",
    "inactive": "This page has no active decision status.",
    "gap": "No visible version applies at this time.",
}


def _timeline(base, page, link, key):
    history = page["decision"]
    day, choice = history["as_of"], history["choice"]
    heading = f"Decision on {_created(day)}" if day else "Current decision"
    if choice:
        excerpt = escape(history["excerpt"])
        url = link(choice)
        label = "Read source paragraph" if excerpt else "Open source"
        anchor = "#passage" if excerpt else ""
        answer = f"""<a class="version" href="{url}"><bdi>{escape(choice["title"])}</bdi></a>
<p class="passage" dir="auto">{excerpt}</p>
<a href="{url}{anchor}">{label}</a>
<code title="SHA-256 {choice['content_sha256']}">{choice['content_sha256'][:12]}</code>"""
    else:
        answer = f'<p>{_PROBLEMS[history["problem"]]}</p>'
    neighbors = ""
    for field, label in (("previous", "Previous decision"), ("next", "Next decision")):
        ref = history[field]
        if ref and (not choice or ref["path"] != choice["path"]):
            neighbors += f'<p>{label} <a href="{link(ref)}"><bdi>{escape(ref["title"])}</bdi></a></p>'
    reset = ""
    if day:
        current = link({**page, "revision": history["revision"], "as_of": ""})
        reset = f'<a href="{current}">Show current</a>'
    return f"""<section class="timeline" aria-label="Decision history">
  <h2>{_icon("clock-3")}{heading}</h2>
  {answer}
  <form method="post" action="{base}search" autocomplete="off">
    <input type="hidden" name="view" value="{key}">
    <label>As of (UTC)<input name="as_of" type="date" value="{day}" required max="9999-12-31"></label>
    <button type="submit">Check date</button>{reset}
  </form>
  {neighbors}
</section><h2 class="cited">Cited version</h2>"""


def browse_page(base, page, back, link, key):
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
    timeline = _timeline(base, page, link, key) if page.get("decision") else ""
    return citation(page, hosted=True, base=base, back=back, related=related, links=links, timeline=timeline)


def recovery(base, title, text, back="", refresh=""):
    target = back or base
    label = "Back to results" if back else "Explore the wiki"
    action = f'<p><a href="{refresh}">Refresh citation</a></p>' if refresh else ""
    return _layout(f"""<section class="panel">
<div class="cover">{_icon("network")}</div>
<div class="prompt"><h1>{title}</h1><p>{text}</p>{action}<a href="{target}">{label}</a></div>
</section>""", sign_out=True, base=base)
