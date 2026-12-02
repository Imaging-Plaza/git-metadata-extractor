# ruff: noqa: INP001
"""Shared page shell for the explainer pages (`ontology_page`, `data_page`).

Pages are single self-contained HTML files: inline CSS/JS, no CDN, no fonts to
fetch, so they open from disk, survive being mailed around and render offline.
Light and dark themes follow the OS, with a toggle that remembers the choice.

Everything interpolated into markup goes through `esc`; JSON embedded in a
`<script>` block goes through `script_json`, because extracted data contains
arbitrary repository text and a literal `</script>` in a README is enough to
break out of the block.
"""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime
from typing import Any

PREFIXES: dict[str, str] = {
    "pulse": "https://open-pulse.epfl.ch/ontology#",
    "schema": "http://schema.org/",
    "org": "http://www.w3.org/ns/org#",
    "prov": "http://www.w3.org/ns/prov#",
    "time": "http://www.w3.org/2006/time#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "dct": "http://purl.org/dc/terms/",
    "wd": "http://www.wikidata.org/entity/",
    "sh": "http://www.w3.org/ns/shacl#",
}

#: One colour per entity class, shared by both pages so a Person is the same
#: orange in the ontology diagram and in the data graph. Mid-luminance values
#: that hold contrast on both the light and the dark background.
TYPE_COLORS: dict[str, str] = {
    "schema:SoftwareSourceCode": "#2f6fde",
    "schema:Person": "#d9761a",
    "org:Organization": "#2a9d6f",
    "pulse:Contribution": "#8a63d2",
    "org:Membership": "#c2457a",
    "schema:ScholarlyArticle": "#b8941f",
    "pulse:Deposit": "#9a7650",
    "pulse:PlatformProfile": "#4f8fb0",
    "pulse:OrganizationProfile": "#3f9e8c",
    "schema:Project": "#7f8a2a",
    "pulse:ExtractionRun": "#6b7a8f",
    "pulse:ExtractionOutput": "#6b7a8f",
    "pulse:SourceSnapshot": "#6b7a8f",
    "prov:SoftwareAgent": "#6b7a8f",
}
FALLBACK_COLOR = "#8a8f98"


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def script_json(value: Any) -> str:
    """JSON that is safe inside `<script type="application/json">`."""
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def expand(curie: str) -> str:
    prefix, sep, local = curie.partition(":")
    if sep and prefix in PREFIXES:
        return PREFIXES[prefix] + local
    return curie


def color_for(type_curie: str | None) -> str:
    return TYPE_COLORS.get(type_curie or "", FALLBACK_COLOR)


def anchor_id(*parts: str) -> str:
    """A stable, URL-safe fragment id from arbitrary text."""
    text = "-".join(parts)
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)


def term_link(curie: str) -> str:
    """A CURIE rendered as a link to its namespace documentation."""
    iri = expand(curie)
    if iri.startswith("http"):
        return f'<a class="term" href="{esc(iri)}" title="{esc(iri)}">{esc(curie)}</a>'
    return f'<code class="term">{esc(curie)}</code>'


def now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


CSS = """
:root {
  --bg: #f7f7f5; --surface: #ffffff; --surface-2: #f0f0ec; --text: #1d1f23;
  --muted: #5d636e; --border: #dcdcd6; --accent: #2f6fde; --accent-soft: #e5edfb;
  --warn: #a35b00; --warn-soft: #fdf1e1; --ok: #1f7a4f; --bad: #b3261e;
  --code: #f2f1ec; --shadow: 0 1px 2px rgba(0,0,0,.05), 0 2px 8px rgba(0,0,0,.04);
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #15171b; --surface: #1d2025; --surface-2: #24282e; --text: #e7e8ea;
    --muted: #9aa1ad; --border: #33383f; --accent: #7aa7f5; --accent-soft: #1f2b40;
    --warn: #f0a54a; --warn-soft: #3a2a15; --ok: #5cc98f; --bad: #f2867f;
    --code: #262a30; --shadow: none; color-scheme: dark;
  }
}
:root[data-theme="dark"] {
  --bg: #15171b; --surface: #1d2025; --surface-2: #24282e; --text: #e7e8ea;
  --muted: #9aa1ad; --border: #33383f; --accent: #7aa7f5; --accent-soft: #1f2b40;
  --warn: #f0a54a; --warn-soft: #3a2a15; --ok: #5cc98f; --bad: #f2867f;
  --code: #262a30; --shadow: none; color-scheme: dark;
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 15px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
code, .mono { font-family: ui-monospace, "Cascadia Code", Menlo, Consolas, monospace; font-size: .88em; }
code { background: var(--code); padding: .05em .35em; border-radius: 4px; }
header.page {
  border-bottom: 1px solid var(--border); background: var(--surface);
  padding: 20px 16px 16px;
}
header.page .inner, main, nav.toc .inner { max-width: 1180px; margin: 0 auto; }
header.page h1 { margin: 0 0 4px; font-size: 1.6rem; letter-spacing: -.01em; }
header.page p.sub { margin: 0; color: var(--muted); }
.meta { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 10px; color: var(--muted); font-size: .88rem; }
.meta b { color: var(--text); font-weight: 600; }
nav.toc {
  position: sticky; top: 0; z-index: 5; background: var(--surface);
  border-bottom: 1px solid var(--border); padding: 0 16px;
}
nav.toc .inner { display: flex; gap: 2px; overflow-x: auto; scrollbar-width: thin; }
nav.toc a { padding: 10px 10px; white-space: nowrap; color: var(--muted); font-size: .9rem; }
nav.toc a:hover { color: var(--text); text-decoration: none; }
nav.toc button {
  margin-left: auto; background: none; border: 1px solid var(--border); color: var(--muted);
  border-radius: 6px; padding: 4px 10px; margin-block: 6px; cursor: pointer; font: inherit; font-size: .85rem;
}
main { padding: 8px 16px 64px; }
section { margin-top: 36px; }
section > h2 { font-size: 1.25rem; margin: 0 0 6px; scroll-margin-top: 56px; }
section > p.lead { color: var(--muted); margin: 0 0 16px; max-width: 80ch; }
h3 { font-size: 1.05rem; margin: 22px 0 8px; scroll-margin-top: 56px; }
.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
  padding: 14px 16px; box-shadow: var(--shadow); margin-bottom: 14px; scroll-margin-top: 56px;
}
.card h3 { margin-top: 0; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.grid { display: grid; gap: 12px; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); }
.tile { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }
.tile .n { font-size: 1.6rem; font-weight: 650; line-height: 1.1; font-variant-numeric: tabular-nums; }
.tile .l { color: var(--muted); font-size: .85rem; overflow-wrap: anywhere; }
.swatch { display: inline-block; width: 10px; height: 10px; border-radius: 3px; flex: none; }
.pill {
  display: inline-block; border: 1px solid var(--border); border-radius: 999px; padding: 0 8px;
  font-size: .78rem; color: var(--muted); background: var(--surface-2); white-space: nowrap;
}
.pill.ok { color: var(--ok); } .pill.bad { color: var(--bad); } .pill.warn { color: var(--warn); }
.pill.accent { color: var(--accent); background: var(--accent-soft); border-color: transparent; }
.table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); }
table { border-collapse: collapse; width: 100%; font-size: .88rem; }
th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
th { background: var(--surface-2); font-weight: 600; position: sticky; top: 0; }
tr:last-child td { border-bottom: none; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.muted { color: var(--muted); }
.callout {
  border-left: 3px solid var(--accent); background: var(--accent-soft); padding: 10px 14px;
  border-radius: 0 8px 8px 0; margin: 12px 0; max-width: 90ch;
}
.callout.warn { border-color: var(--warn); background: var(--warn-soft); }
details { margin: 6px 0; }
details > summary { cursor: pointer; color: var(--muted); }
details[open] > summary { margin-bottom: 6px; }
.narrative { max-width: 85ch; }
.diagram { width: 100%; height: auto; display: block; }
.diagram text { fill: var(--text); font: 12px system-ui, sans-serif; }
.diagram .edge { stroke: var(--muted); stroke-width: 1.3; fill: none; opacity: .75; }
.diagram .edge-label { fill: var(--muted); font-size: 10.5px; paint-order: stroke; stroke: var(--bg); stroke-width: 4px; }
.diagram .node rect { stroke-width: 1.5; }
.diagram .node text { font-weight: 600; }
.diagram .node { cursor: pointer; }
.diagram.focus .edge, .diagram.focus .edge-label, .diagram.focus .node { opacity: .15; }
.diagram.focus .hl { opacity: 1 !important; }
input[type=search] {
  width: 100%; max-width: 360px; padding: 6px 10px; border-radius: 6px;
  border: 1px solid var(--border); background: var(--surface); color: var(--text); font: inherit;
}
.tabs { display: flex; gap: 6px; flex-wrap: wrap; margin: 6px 0 14px; }
.tabs button {
  border: 1px solid var(--border); background: var(--surface); color: var(--text);
  padding: 5px 12px; border-radius: 999px; cursor: pointer; font: inherit; font-size: .9rem;
}
.tabs button[aria-selected="true"] { background: var(--accent); border-color: var(--accent); color: #fff; }
[hidden] { display: none !important; }
footer { color: var(--muted); font-size: .85rem; margin-top: 48px; border-top: 1px solid var(--border); padding-top: 12px; }
@media (max-width: 640px) {
  header.page h1 { font-size: 1.3rem; }
  .grid { grid-template-columns: repeat(2, 1fr); }
}
"""

BASE_JS = """
(function () {
  var root = document.documentElement;
  try { var saved = localStorage.getItem('gme-explain-theme'); if (saved) root.dataset.theme = saved; } catch (e) {}
  var btn = document.getElementById('theme-toggle');
  if (btn) btn.addEventListener('click', function () {
    var dark = root.dataset.theme ? root.dataset.theme === 'dark'
      : window.matchMedia('(prefers-color-scheme: dark)').matches;
    root.dataset.theme = dark ? 'light' : 'dark';
    try { localStorage.setItem('gme-explain-theme', root.dataset.theme); } catch (e) {}
  });
  document.querySelectorAll('[data-tabs]').forEach(function (group) {
    var buttons = group.querySelectorAll('button[data-tab]');
    buttons.forEach(function (b) {
      b.addEventListener('click', function () {
        buttons.forEach(function (o) {
          var on = o === b; o.setAttribute('aria-selected', on);
          var panel = document.getElementById(o.dataset.tab); if (panel) panel.hidden = !on;
        });
      });
    });
  });
})();
"""


def page(  # noqa: PLR0913 - one keyword per page region
    *,
    title: str,
    subtitle: str,
    meta: list[tuple[str, str]],
    toc: list[tuple[str, str]],
    body: str,
    footer: str,
    extra_js: str = "",
) -> str:
    """Wrap section markup in the shared shell. `meta` values are pre-escaped."""
    meta_html = "".join(f"<span>{esc(k)}: <b>{v}</b></span>" for k, v in meta)
    toc_html = "".join(f'<a href="#{esc(anchor)}">{esc(label)}</a>' for anchor, label in toc)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(subtitle)}">
<style>{CSS}</style>
</head>
<body>
<header class="page"><div class="inner">
<h1>{esc(title)}</h1>
<p class="sub">{esc(subtitle)}</p>
<div class="meta">{meta_html}</div>
</div></header>
<nav class="toc" aria-label="Sections"><div class="inner">{toc_html}
<button id="theme-toggle" type="button" title="Toggle light/dark">Theme</button></div></nav>
<main>
{body}
<footer>{footer}</footer>
</main>
<script>{BASE_JS}</script>
{f"<script>{extra_js}</script>" if extra_js else ""}
</body>
</html>
"""
