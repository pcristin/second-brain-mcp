"""Self-contained reader pages. Only application assets supply markup."""
import base64
from datetime import date
import hashlib
from html import escape
from pathlib import Path

from .viewer_markdown import render_markdown


_CSS = Path(__file__).with_name("viewer.css").read_text(encoding="utf-8")
_ART = Path(__file__).with_name("viewer_art.svg").read_text(encoding="utf-8")
_STYLE_HASH = base64.b64encode(hashlib.sha256(_CSS.encode()).digest()).decode()
CSP = (
    "default-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
    f"style-src 'sha256-{_STYLE_HASH}'"
)

# A tab can visit the same URL as another tab. A row number only identifies
# the selected page for as long as the order of this list remains intact.
_FOCUS = """const toggle = document.querySelector('.toggle-nav');
const library = document.getElementById('library');
const narrow = matchMedia('(max-width: 800px)');
function showNavigation(open) {
  toggle.hidden = !narrow.matches;
  toggle.setAttribute('aria-expanded', String(open));
  library.hidden = narrow.matches && !open;
  if (!library.hidden) library.querySelectorAll('nav > ul').forEach(group => {
    const row = group.querySelector('[aria-current]')?.getBoundingClientRect();
    const box = group.getBoundingClientRect();
    if (row && (row.top < box.top || row.bottom > box.bottom)) {
      group.scrollTop += row.top - box.top - Math.max(0, (box.height - row.height) / 2);
    }
  });
}
showNavigation(library.hasAttribute('data-reopen'));
narrow.addEventListener('change', () => showNavigation(false));
toggle.addEventListener('click', () => showNavigation(library.hidden));
const list = document.getElementById('results');
const rows = list.querySelectorAll('h2 a');
rows.forEach((row, index) => row.addEventListener('click', event => {
  if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
    history.replaceState({list: list.dataset.list, index}, '');
  }
}));
addEventListener('pageshow', () => {
  const state = history.state;
  if (state?.list === list.dataset.list && Number.isInteger(state.index)) rows[state.index]?.focus();
});"""
_FOCUS_HASH = base64.b64encode(hashlib.sha256(_FOCUS.encode()).digest()).decode()
_FOCUS_TAG = f"<script>{_FOCUS}</script>"


def content_policy(html):
    if _FOCUS_TAG in html:
        return f"{CSP}; script-src 'sha256-{_FOCUS_HASH}'"
    return CSP


def _icon(name):
    return f'<svg class="{name}" aria-hidden="true"><use href="#{name}"></use></svg>'


def _layout(main, *, reading=False, sign_out=False, base="/viewer/"):
    logout = (f'<form class="logout" method="post" action="{base}logout">'
              '<button type="submit">Sign out</button></form>' if sign_out else "")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wiki reader · Second Brain</title>
<style>{_CSS}</style>
</head>
<body class="{'reading' if reading else 'gate'}">
{_ART}
<header><div class="wrap bar">
  <div class="brand">{_icon("pages")}Second Brain <span>Wiki reader</span></div>
  <div class="mode">{_icon("lock-keyhole")}Read only</div>
  {logout}
</div></header>
<main>{main}</main>
</body>
</html>"""


def message(title, text, *, hosted=False):
    return _layout(f"""<section class="panel">
<div class="cover">{_icon("network")}</div>
<div class="prompt"><h1>{escape(title)}</h1><p>{escape(text)}</p></div>
</section>""", sign_out=hosted)


def unlock(*, invalid=False, hosted=False, browse=False):
    if hosted:
        title, label, action = "Sign in to your wiki", "Viewer key", "/viewer/open"
        hint = "Use your private viewer key to read the selected citation."
        failure = "That key didn’t match. Check your viewer key and try again."
    else:
        title, label, action = "Open your citation", "Access code", "/open"
        hint = "Paste the access code from your terminal to read the selected wiki page."
        failure = "That code didn’t match. Check your terminal and try again."
    submit = "Sign in" if hosted else "Open citation"
    if browse:
        if hosted:
            hint = "Use your private viewer key to search and browse this wiki."
        else:
            title, submit = "Open your wiki", "Open wiki"
            hint = "Paste the access code from your terminal to search and browse this wiki."
    error = f'<p id="code-error" role="alert">{failure}</p>' if invalid else ""
    feedback = ('aria-invalid="true" aria-describedby="code-error expiry"' if invalid
                else 'aria-describedby="expiry"')
    return _layout(f"""<section class="panel">
<div class="cover">{_icon("network")}</div>
<div class="prompt">
  <h1>{title}</h1>
  <p>{hint}</p>
  <form method="post" action="{action}" autocomplete="{'on' if hosted else 'off'}">
    <label for="code">{label}</label>
    <input type="password" id="code" name="code" required maxlength="64"
           autocomplete="{'current-password' if hosted else 'one-time-code'}"
           spellcheck="false" autocapitalize="none" autofocus {feedback}>
    {error}
    <button type="submit">{submit} {_icon("arrow-right")}</button>
  </form>
  <p id="expiry">{_icon("clock-3")}{'Sessions last 10 minutes' if hosted else 'Code expires 10 minutes after launch'}</p>
</div>
</section>""")


def _created(value):
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return "Date unknown"
    return f'<time datetime="{day.isoformat()}">{day:%B} {day.day}, {day.year}</time>'


def _effective(history):
    def when(value):
        return _created(value) if len(value) == 10 else escape(value.replace("T", " ").replace("Z", " UTC"))

    start, end = history["valid_from"], history["valid_until"]
    text = f"Effective from {when(start)}" if start else "Start unknown"
    return text + (f" until {when(end)}" if end else "")


def citation(page, *, hosted=False, base="/viewer/", back="", related="", links=(), timeline=""):
    body = render_markdown(page["content"], title=page["title"], links=links, identify_passage=bool(timeline))
    history = page.get("decision") or page.get("validity")
    status = escape((history or page)["status"].capitalize())
    dates = _effective(history) if history else _created(page["created"])
    route = (f'<a class="back" href="{back}">{_icon("arrow-right")}Back to results</a>' if back else "")
    scope = f' · {escape(page["scope"])}' if back else ""
    return _layout(f"""<div class="cover">
  <div class="wrap heading">
    <div>
      {route}
      <div class="kind">{_icon("file-text")}{escape(page["page_type"])}{scope}</div>
      <h1 dir="auto">{escape(page["title"])}</h1>
      <div class="meta"><span class="status">{status}</span>
      <span class="effective">{_icon("calendar-days")}<span>{dates}</span></span></div>
    </div>
    {_icon("network")}
  </div>
</div>
<div class="wrap columns">
  <div>
    {timeline}
    <article aria-label="Page text" dir="auto">{body or '<p>This page has no body text.</p>'}</article>
    {related}
  </div>
  <aside aria-labelledby="source">
    <h2 id="source">{_icon("badge-check")}{"Verified citation" if history else "Verified source"}</h2>
    <dl>
      <dt>Wiki path</dt><dd><code>{escape(page["path"])}</code></dd>
      <dt>SHA-256</dt><dd><code>{escape(page["content_sha256"])}</code></dd>
    </dl>
    <details>
      <summary>What was verified? {_icon("chevron-down")}</summary>
      <p>The file matched the citation’s SHA-256 digest when you opened it, including
      metadata and line endings. The check covers this file only. Links may show
      current page titles or be omitted.</p>
    </details>
  </aside>
</div>""", reading=True, sign_out=hosted, base=base)
