"""Exercise the viewer's Markdown subset and application-supplied link spans."""
from html.parser import HTMLParser
import unittest

from second_brain_mcp.viewer_markdown import render_markdown


class Fragment(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.attributes = []
        self.text = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes.extend(attrs)

    def handle_data(self, data):
        self.text.append(data)


class ViewerMarkdownTests(unittest.TestCase):
    def test_only_verified_mentions_become_links_and_never_in_code(self):
        label = "**North** <img> & map"
        content = f"\x001\x00 {label} See {label} and `{label}`.\n~~~\n{label}\n~~~"
        positions = [content.index(label, content.index("See")), content.index("`") + 1,
                     content.rindex(label)]
        html = render_markdown(content, title="Map",
                               links=[(i, i + len(label), "/viewer/?v=1") for i in positions])
        fragment = Fragment(html)
        self.assertEqual(fragment.attributes, [("href", "/viewer/?v=1")])
        self.assertNotIn("img", fragment.tags)
        escaped = "**North** &lt;img&gt; &amp; map"
        self.assertIn(f'See <a href="/viewer/?v=1">{escaped}</a> and <code>{escaped}</code>.', html)
        self.assertIn(f"<pre><code>{escaped}</code></pre>", html)
        self.assertNotIn("\0", html)

    def test_verified_mention_in_initial_heading_is_compared_as_text(self):
        text = "\n# North & South\n\n# North & South"
        links = [(i, i + 5, "/viewer/?v=1") for i in (text.index("North"), text.rindex("North"))]
        result = render_markdown(text, title="North & South", links=links)
        self.assertEqual(result, '<h2><a href="/viewer/?v=1">North</a> &amp; South</h2>')

    def test_only_the_matching_initial_title_is_omitted(self):
        content = " \n\n# Moon garden\n\nBy touch\nafter dark.\n\n# Moon garden"
        result = render_markdown(content, title="Moon garden")
        self.assertEqual(result, "<p>By touch after dark.</p>\n<h2>Moon garden</h2>")
        self.assertEqual(render_markdown("# Other", title="Moon"), "<h2>Other</h2>")
        self.assertEqual(render_markdown("\n# Moon\n", title="Moon"), "")

    def test_sections_lists_and_quotations_keep_their_boundaries(self):
        content = """## Shape

Use **triangles** for _moonflowers_.
- Raised edge
- Flat base

### Method
1. Find the marker
2. Feel the *corners*
> After dark
> in the garden
---
#### Result
Volunteers can identify them by touch."""
        self.assertEqual(render_markdown(content, title="Markers"), """<h2>Shape</h2>
<p>Use <strong>triangles</strong> for <em>moonflowers</em>.</p>
<ul><li>Raised edge</li><li>Flat base</li></ul>
<h3>Method</h3>
<ol><li>Find the marker</li><li>Feel the <em>corners</em></li></ol>
<blockquote>After dark in the garden</blockquote>
<hr>
<h4>Result</h4>
<p>Volunteers can identify them by touch.</p>""")

    def test_literal_code_preserves_whitespace_and_escapes_markup(self):
        content = "Use `**A** < B`.\n````html\n  <b>\n```\n\n# literal\n````\nAfter"
        self.assertEqual(render_markdown(content, title="Example"),
                         "<p>Use <code>**A** &lt; B</code>.</p>\n"
                         "<pre><code>  &lt;b&gt;\n```\n\n# literal</code></pre>\n<p>After</p>")
        self.assertEqual(render_markdown("~~~\n</code>\n**raw**", title="Example"),
                         "<pre><code>&lt;/code&gt;\n**raw**</code></pre>")

    def test_raw_html_and_destinations_are_only_text(self):
        content = """## <img src="https://example.test/track">
**</strong><script>alert(1)</script>** &amp;
[bad](javascript:alert(1)) ![x](https://example.test/image)
> <iframe srcdoc="attack">
- <svg onload="attack">
1. <!-- comment -->
```"><img src=x>
</code></pre><style>body{display:none}</style>
```"""
        fragment = Fragment(render_markdown(content, title="Example"))
        self.assertEqual(fragment.tags, ["h2", "p", "strong", "blockquote", "ul", "li",
                                         "ol", "li", "pre", "code"])
        self.assertEqual(fragment.attributes, [])
        text = "".join(fragment.text)
        for literal in ("<img", "<script>", "&amp;", "<svg", "<!-- comment -->", "</code></pre>"):
            self.assertIn(literal, text)

    def test_punctuation_and_delimiter_runs_stay_literal(self):
        content = "moon_garden_id and 3 * 4 * 5.\n\n" + "*" * 50_000 + "end"
        result = render_markdown(content, title="Example")
        self.assertIn("moon_garden_id and 3 * 4 * 5.", result)
        self.assertIn("*" * 50_000 + "end", result)
