# ruff: noqa: INP001
"""Render a self-contained HTML explainer of one `/v2/extract` response.

Accepts what the API returns: the response itself, the `GET /v2/jobs/{id}`
record wrapping it in `result`, or a bare JSON-LD document with an `@graph`.
Only the `jsonld` output format is supported.

    python scripts/explain/data_page.py data/dev-instance/octocat--Hello-World.json
    python scripts/explain/data_page.py result.json --out page.html \
        --ontology-href ontology.html --narrative notes.html

The page shows the canonical graph (interactive), every entity by class, the
substrate's per-source slices and what each source contributed, the run report
and the warnings. Extraction output contains personal data gathered from public
sources (names, ORCID iDs, GitHub handles): the page is written locally and
nothing is uploaded.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _html import (
    TYPE_COLORS,
    anchor_id,
    color_for,
    esc,
    now_utc,
    page,
    script_json,
    term_link,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_DIR = REPO_ROOT / "data" / "explain"

#: Classes whose nodes start hidden in the graph: every Person has one or more
#: profiles, so they double the node count without adding structure.
HIDDEN_BY_DEFAULT = {"pulse:PlatformProfile", "pulse:OrganizationProfile"}
TYPE_ORDER = [
    "schema:SoftwareSourceCode", "schema:Person", "org:Organization", "schema:ScholarlyArticle",
    "pulse:Contribution", "org:Membership", "pulse:Deposit", "schema:Project",
    "pulse:PlatformProfile", "pulse:OrganizationProfile",
]
SHAPE_FOR_TYPE = {
    "schema:SoftwareSourceCode": "RepositoryShape", "schema:Person": "PersonShape",
    "org:Organization": "OrganizationShape", "schema:ScholarlyArticle": "ArticleShape",
    "pulse:Contribution": "ContributionShape", "org:Membership": "MembershipShape",
    "pulse:Deposit": "DepositShape", "schema:Project": "ProjectShape",
    "pulse:PlatformProfile": "PlatformProfileShape", "pulse:OrganizationProfile": "OrganizationProfileShape",
}
MAX_COLUMNS = 7
MAX_LIST = 4
MAX_TEXT = 160


class InputError(ValueError):
    pass


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------


def load_response(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        message = "expected a JSON object"
        raise InputError(message)
    if isinstance(data.get("result"), dict) and "output" in data["result"]:
        data = data["result"]
    if "output" not in data and "@graph" in data:
        data = {"output": data}
    output = data.get("output")
    if not isinstance(output, dict) or not isinstance(output.get("@graph"), list):
        message = "no JSON-LD `output.@graph` found; request the extraction with output_format=jsonld"
        raise InputError(message)
    return data


def type_of(node: dict[str, Any]) -> str:
    node_type = node.get("@type", "?")
    if isinstance(node_type, list):
        return str(node_type[0]) if node_type else "?"
    return str(node_type)


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def ref_id(value: Any) -> str | None:
    if isinstance(value, dict) and isinstance(value.get("@id"), str) and len(value) == 1:
        return value["@id"]
    return None


def label_of(node: dict[str, Any]) -> str:
    for key in ("schema:name", "pulse:platformUsername", "pulse:organizationHandle", "pulse:repositoryHandle"):
        values = [v for v in as_list(node.get(key)) if isinstance(v, (str, int, float))]
        if values:
            return str(values[0])
    node_id = str(node.get("@id", "?"))
    if "__" in node_id:  # composite Membership / Contribution ids
        left, _, right = node_id.partition("__")
        return f"{_tail(left)} → {_tail(right)}"
    return _tail(node_id)


def _tail(iri: str) -> str:
    return iri.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1] or iri


def index_graph(graph: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(n["@id"]): n for n in graph if isinstance(n, dict) and "@id" in n}


def graph_edges(index: dict[str, dict[str, Any]]) -> list[tuple[str, str, str]]:
    edges: list[tuple[str, str, str]] = []
    for node_id, node in index.items():
        for key, value in node.items():
            if key.startswith("@"):
                continue
            for item in as_list(value):
                target = ref_id(item)
                if target and target in index and target != node_id:
                    edges.append((node_id, key, target))
    return edges


def root_id(response: dict[str, Any], index: dict[str, dict[str, Any]]) -> str | None:
    source = str(response.get("source_url") or "").rstrip("/")
    if not source:
        return None
    if "://" not in source:
        source = f"https://{source}"
    source = source.replace("://www.", "://")
    return source if source in index else None


# --------------------------------------------------------------------------
# rendering helpers
# --------------------------------------------------------------------------


def _short(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def render_value(value: Any, index: dict[str, dict[str, Any]]) -> str:  # noqa: PLR0911
    target = ref_id(value)
    if target is not None:
        if target in index:
            node = index[target]
            return (
                f'<a href="#{esc(anchor_id("e", target))}" title="{esc(target)}">'
                f'<span class="swatch" style="background:{color_for(type_of(node))}"></span> '
                f"{esc(_short(label_of(node)))}</a>"
            )
        if target.startswith(("http://", "https://")):
            return f'<a href="{esc(target)}" rel="noopener">{esc(_short(target))}</a>'
        return f"<code>{esc(_short(target))}</code>"
    if isinstance(value, dict):
        if "@value" in value:
            return esc(_short(str(value["@value"])))
        return f"<code>{esc(_short(json.dumps(value, ensure_ascii=False)))}</code>"
    text = str(value)
    if text.startswith(("https://", "http://")):
        return f'<a href="{esc(text)}" rel="noopener">{esc(_short(text))}</a>'
    if ":" in text and " " not in text and text.split(":", 1)[0] in {"pulse", "wd", "schema"}:
        return term_link(text)
    return esc(_short(text))


def render_cell(value: Any, index: dict[str, dict[str, Any]]) -> str:
    items = as_list(value)
    if not items:
        return ""
    shown = "<br>".join(render_value(v, index) for v in items[:MAX_LIST])
    if len(items) > MAX_LIST:
        rest = "<br>".join(render_value(v, index) for v in items[MAX_LIST:])
        shown += f"<details><summary>+{len(items) - MAX_LIST} more</summary>{rest}</details>"
    return shown


def tile(number: Any, label: str, color: str | None = None) -> str:
    swatch = f'<span class="swatch" style="background:{color}"></span> ' if color else ""
    return f'<div class="tile"><div class="n">{esc(number)}</div><div class="l">{swatch}{esc(label)}</div></div>'


def shape_link(type_curie: str, ontology_href: str | None) -> str:
    shape = SHAPE_FOR_TYPE.get(type_curie)
    if not (ontology_href and shape):
        return ""
    return f' <a class="pill" href="{esc(ontology_href)}#{esc(anchor_id("shape", "canonical", shape))}">shape</a>'


# --------------------------------------------------------------------------
# sections
# --------------------------------------------------------------------------


def entity_tables(index: dict[str, dict[str, Any]], ontology_href: str | None) -> tuple[str, list[tuple[str, int]]]:
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in index.values():
        by_type[type_of(node)].append(node)
    ordered = sorted(by_type, key=lambda t: (TYPE_ORDER.index(t) if t in TYPE_ORDER else 99, t))
    parts: list[str] = []
    for type_curie in ordered:
        nodes = sorted(by_type[type_curie], key=lambda n: label_of(n).lower())
        frequency: Counter[str] = Counter(k for n in nodes for k in n if not k.startswith("@"))
        columns = sorted(frequency, key=lambda k: (k != "schema:name", -frequency[k], k))
        shown, hidden = columns[:MAX_COLUMNS], columns[MAX_COLUMNS:]
        head = "".join(f"<th>{term_link(c)}</th>" for c in shown)
        if hidden:
            head += "<th>other</th>"
        rows = []
        for node in nodes:
            node_id = str(node["@id"])
            cells = "".join(f"<td>{render_cell(node.get(c), index)}</td>" for c in shown)
            if hidden:
                extra = "".join(
                    f"<div>{term_link(c)}: {render_cell(node.get(c), index)}</div>" for c in hidden if c in node
                )
                cells += f"<td>{f'<details><summary>{sum(c in node for c in hidden)}</summary>{extra}</details>' if extra else ''}</td>"
            id_html = (
                f'<a href="{esc(node_id)}" rel="noopener">{esc(_short(node_id))}</a>'
                if node_id.startswith("http") else f"<code>{esc(_short(node_id))}</code>"
            )
            rows.append(
                f'<tr id="{esc(anchor_id("e", node_id))}" class="entity-row">'
                f'<td><b>{esc(_short(label_of(node)))}</b><br><span class="muted">{id_html}</span></td>{cells}</tr>',
            )
        parts.append(
            f'<h3 id="{esc(anchor_id("type", type_curie))}"><span class="swatch" style="background:{color_for(type_curie)}"></span>'
            f'{term_link(type_curie)} <span class="pill">{len(nodes)}</span>{shape_link(type_curie, ontology_href)}</h3>'
            f'<div class="table-wrap"><table><thead><tr><th>Entity</th>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>',
        )
    counts = [(t, len(by_type[t])) for t in ordered]
    return "".join(parts), counts


GRAPH_JS = """
(function () {
  var data = JSON.parse(document.getElementById('graph-data').textContent);
  var svg = document.getElementById('graph');
  var info = document.getElementById('graph-info');
  if (!svg || !data.nodes.length) return;
  var NS = 'http://www.w3.org/2000/svg', W = 1000, H = 640;
  var hidden = new Set(data.hidden);
  var byId = {}; data.nodes.forEach(function (n, i) { n.i = i; byId[n.id] = n; });

  function visible() { return data.nodes.filter(function (n) { return !hidden.has(n.type); }); }
  function layout(nodes) {
    var n = nodes.length, k = Math.sqrt(W * H / Math.max(n, 1)) * 0.6;
    nodes.forEach(function (d, i) {
      var a = i * 2.399963, r = 18 * Math.sqrt(i + 1);
      d.x = W / 2 + r * Math.cos(a); d.y = H / 2 + r * Math.sin(a);
      if (d.root) { d.x = W / 2; d.y = H / 2; }
    });
    var set = new Set(nodes.map(function (d) { return d.id; }));
    var links = data.edges.filter(function (e) { return set.has(e.s) && set.has(e.t); });
    var t = W / 8;
    for (var it = 0; it < 320; it++) {
      nodes.forEach(function (d) { d.dx = 0; d.dy = 0; });
      for (var a = 0; a < n; a++) for (var b = a + 1; b < n; b++) {
        var u = nodes[a], v = nodes[b], dx = u.x - v.x, dy = u.y - v.y;
        var d2 = dx * dx + dy * dy || 0.01, f = k * k / d2;
        u.dx += dx * f; u.dy += dy * f; v.dx -= dx * f; v.dy -= dy * f;
      }
      links.forEach(function (e) {
        var u = byId[e.s], v = byId[e.t], dx = u.x - v.x, dy = u.y - v.y;
        var d = Math.sqrt(dx * dx + dy * dy) || 0.01, f = d / k;
        u.dx -= dx * f; u.dy -= dy * f; v.dx += dx * f; v.dy += dy * f;
      });
      nodes.forEach(function (d) {
        d.dx += (W / 2 - d.x) * 0.06; d.dy += (H / 2 - d.y) * 0.06;
        var m = Math.sqrt(d.dx * d.dx + d.dy * d.dy) || 1, s = Math.min(m, t) / m;
        if (!d.root) { d.x += d.dx * s; d.y += d.dy * s; }
      });
      t *= 0.985;
    }
    // Fit the unbounded layout into the viewport instead of clamping during
    // the simulation, which piles weakly linked nodes up on the border.
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, pad = 40;
    nodes.forEach(function (d) { x0 = Math.min(x0, d.x); y0 = Math.min(y0, d.y); x1 = Math.max(x1, d.x); y1 = Math.max(y1, d.y); });
    var sc = Math.min((W - 2 * pad) / Math.max(x1 - x0, 1), (H - 2 * pad) / Math.max(y1 - y0, 1), 1.5);
    var ox = (W - (x1 - x0) * sc) / 2, oy = (H - (y1 - y0) * sc) / 2;
    nodes.forEach(function (d) { d.x = ox + (d.x - x0) * sc; d.y = oy + (d.y - y0) * sc; });
    return links;
  }
  function el(name, attrs, parent) {
    var e = document.createElementNS(NS, name);
    for (var a in attrs) e.setAttribute(a, attrs[a]);
    if (parent) parent.appendChild(e); return e;
  }
  function select(node, links) {
    svg.classList.add('focus');
    svg.querySelectorAll('.hl').forEach(function (e) { e.classList.remove('hl'); });
    var near = new Set([node.id]);
    links.forEach(function (e) { if (e.s === node.id || e.t === node.id) { near.add(e.s); near.add(e.t); e.el.classList.add('hl'); } });
    near.forEach(function (id) { if (byId[id].el) byId[id].el.classList.add('hl'); });
    var rel = links.filter(function (e) { return e.s === node.id || e.t === node.id; }).map(function (e) {
      var other = byId[e.s === node.id ? e.t : e.s];
      return '<li>' + (e.s === node.id ? '' : '← ') + '<code>' + esc(e.p) + '</code> ' + (e.s === node.id ? '→ ' : '') + esc(other.label) + '</li>';
    });
    info.innerHTML = '<p><span class="swatch" style="background:' + node.color + '"></span> <code>' + esc(node.type) + '</code></p>' +
      '<p><b>' + esc(node.label) + '</b><br><span class="muted mono" style="word-break:break-all">' + esc(node.id) + '</span></p>' +
      '<p><a href="#' + node.anchor + '">Jump to its row ↓</a></p><ul style="padding-left:18px;margin:0">' + rel.join('') + '</ul>';
  }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
  function render() {
    while (svg.lastChild) svg.removeChild(svg.lastChild);
    var nodes = visible(), links = layout(nodes);
    var gEdges = el('g', {}, svg), gNodes = el('g', {}, svg);
    links.forEach(function (e) {
      var u = byId[e.s], v = byId[e.t];
      e.el = el('line', {x1: u.x, y1: u.y, x2: v.x, y2: v.y, 'class': 'edge'}, gEdges);
      el('title', {}, e.el).textContent = u.label + ' — ' + e.p + ' → ' + v.label;
    });
    nodes.forEach(function (d) {
      var g = el('g', {'class': 'node', transform: 'translate(' + d.x + ',' + d.y + ')'}, gNodes);
      el('circle', {r: d.root ? 11 : 6.5, fill: d.color, stroke: 'var(--surface)', 'stroke-width': 1.5}, g);
      el('title', {}, g).textContent = d.label + ' (' + d.type + ')';
      if (d.root || nodes.length <= 45 || d.type === 'org:Organization' || d.type === 'schema:SoftwareSourceCode' || d.type === 'schema:ScholarlyArticle') {
        var label = el('text', {x: 10, y: 4, 'class': 'edge-label'}, g);
        label.textContent = d.label.length > 28 ? d.label.slice(0, 27) + '…' : d.label;
      }
      g.addEventListener('click', function (ev) { ev.stopPropagation(); select(d, links); });
      d.el = g;
    });
    svg.addEventListener('click', function () { svg.classList.remove('focus'); });
  }
  document.querySelectorAll('input[data-type-toggle]').forEach(function (box) {
    box.checked = !hidden.has(box.dataset.typeToggle);
    box.addEventListener('change', function () {
      if (box.checked) hidden.delete(box.dataset.typeToggle); else hidden.add(box.dataset.typeToggle);
      render();
    });
  });
  var vb = [0, 0, W, H];
  function setVb() { svg.setAttribute('viewBox', vb.join(' ')); }
  svg.addEventListener('wheel', function (ev) {
    ev.preventDefault();
    var r = svg.getBoundingClientRect(), s = ev.deltaY > 0 ? 1.12 : 1 / 1.12;
    var mx = vb[0] + (ev.clientX - r.left) / r.width * vb[2], my = vb[1] + (ev.clientY - r.top) / r.height * vb[3];
    vb = [mx - (mx - vb[0]) * s, my - (my - vb[1]) * s, vb[2] * s, vb[3] * s]; setVb();
  }, {passive: false});
  var drag = null;
  svg.addEventListener('pointerdown', function (ev) { if (ev.target === svg) drag = [ev.clientX, ev.clientY, vb[0], vb[1]]; });
  window.addEventListener('pointerup', function () { drag = null; });
  window.addEventListener('pointermove', function (ev) {
    if (!drag) return; var r = svg.getBoundingClientRect();
    vb[0] = drag[2] - (ev.clientX - drag[0]) / r.width * vb[2]; vb[1] = drag[3] - (ev.clientY - drag[1]) / r.height * vb[3]; setVb();
  });
  document.getElementById('graph-reset').addEventListener('click', function () { vb = [0, 0, W, H]; setVb(); });
  render();
})();
"""


def graph_section(index: dict[str, dict[str, Any]], root: str | None, counts: list[tuple[str, int]]) -> str:
    nodes = [
        {
            "id": node_id, "label": label_of(node), "type": type_of(node),
            "color": color_for(type_of(node)), "root": node_id == root,
            "anchor": anchor_id("e", node_id),
        }
        for node_id, node in index.items()
    ]
    edges = [{"s": s, "p": p, "t": t} for s, p, t in graph_edges(index)]
    hidden = sorted(t for t, _ in counts if t in HIDDEN_BY_DEFAULT)
    toggles = "".join(
        f'<label style="white-space:nowrap"><input type="checkbox" data-type-toggle="{esc(t)}"> '
        f'<span class="swatch" style="background:{color_for(t)}"></span> {esc(t)} ({n})</label> '
        for t, n in counts
    )
    payload = script_json({"nodes": nodes, "edges": edges, "hidden": hidden})
    return f"""
<section id="graph-section">
<h2>The canonical graph</h2>
<p class="lead">Every node is an entity in <code>output.@graph</code>; every line is a property whose value
references another entity in the graph. The larger node is the extracted root. Click a node for its links;
scroll to zoom, drag the background to pan. Profiles start hidden: tick them to see how identities attach.</p>
<div class="card">
<div style="display:flex;flex-wrap:wrap;gap:6px 14px;font-size:.88rem">{toggles}
<button type="button" id="graph-reset" class="pill" style="cursor:pointer">reset view</button></div>
<div style="display:grid;grid-template-columns:minmax(0,3fr) minmax(220px,1fr);gap:14px;margin-top:10px" class="graph-grid">
<svg id="graph" class="diagram" viewBox="0 0 1000 640" style="border:1px solid var(--border);border-radius:8px;background:var(--surface-2);touch-action:none" role="img" aria-label="Entity graph"></svg>
<div id="graph-info" class="muted" style="font-size:.9rem">Select a node.</div>
</div></div>
<script type="application/json" id="graph-data">{payload}</script>
<style>@media (max-width: 760px) {{ .graph-grid {{ grid-template-columns: 1fr !important; }} }}</style>
</section>
"""


def substrate_section(response: dict[str, Any]) -> str:
    substrate = response.get("substrate")
    if not isinstance(substrate, dict) or not substrate.get("@graph"):
        return (
            '<section id="substrate"><h2>Substrate (raw layer)</h2><p class="lead">Not in this response. '
            "Start the server with <code>V2_SUBSTRATE_ENABLED=true</code> to also receive each source's raw "
            "assertions as named graphs.</p></section>"
        )
    slices: list[tuple[str, str, list[dict[str, Any]]]] = []
    rows: list[str] = []
    meta_nodes: list[dict[str, Any]] = []
    for named in substrate["@graph"]:
        iri = str(named.get("@id", ""))
        nodes = [n for n in named.get("@graph", []) if isinstance(n, dict)]
        if iri.endswith("#meta"):
            kind, meta_nodes = "meta", nodes
        elif iri.endswith("#evidence"):
            kind = "evidence"
        else:
            kind = iri.rsplit(":", 1)[-1]
            slices.append((kind, iri, nodes))
        types = Counter(type_of(n) for n in nodes)
        breakdown = ", ".join(f"{esc(t)} {c}" for t, c in types.most_common(8))
        rows.append(
            f'<tr><td><span class="pill {"accent" if kind not in {"meta", "evidence"} else ""}">{esc(kind)}</span></td>'
            f'<td class="mono">{esc(iri)}</td><td class="num">{len(nodes)}</td><td class="muted">{breakdown}</td></tr>',
        )

    seen: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for platform, _iri, nodes in slices:
        for node in nodes:
            if "@id" in node:
                seen[str(node["@id"])].append((platform, node))
    multi = [(node_id, copies) for node_id, copies in seen.items() if len(copies) > 1]
    multi_rows = "".join(
        f'<tr><td><b>{esc(_short(label_of(copies[0][1])))}</b><br><span class="muted mono">{esc(_short(node_id))}</span></td>'
        f"<td>{esc(type_of(copies[0][1]))}</td><td>"
        + "".join(
            f'<div><span class="pill accent">{esc(platform)}</span> '
            + ", ".join(
                esc(k) for k in sorted(node) if not k.startswith("@") and k != "pulse:partOfRun"
            )
            + "</div>"
            for platform, node in copies
        )
        + "</td></tr>"
        for node_id, copies in sorted(multi, key=lambda item: label_of(item[1][0][1]).lower())[:60]
    )
    snapshots = [n for n in meta_nodes if type_of(n) == "pulse:SourceSnapshot"]
    snap_rows = "".join(
        f"<tr><td>{esc(n.get('pulse:platform', ''))}</td><td>{esc(n.get('schema:softwareVersion', ''))}</td>"
        f'<td class="mono">{esc(n.get("@id"))}</td></tr>'
        for n in snapshots
    )
    return f"""
<section id="substrate">
<h2>Substrate (raw layer)</h2>
<p class="lead">The same extraction, as the sources said it: one named graph per platform slice of this run,
plus a <code>#meta</code> graph describing the run itself (and an <code>#evidence</code> graph of
retrieval activity when present). These IRIs embed the run id, which is what makes the store append-only.</p>
<div class="table-wrap"><table><thead><tr><th>Slice</th><th>Named graph</th><th>Nodes</th><th>Types</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<h3>Entities asserted by more than one source ({len(multi)})</h3>
<p class="muted">An entity with two sources is emitted once per source, its properties partitioned between the copies.
Each line lists the properties that source contributed.</p>
{f'<div class="table-wrap"><table><thead><tr><th>Entity</th><th>Type</th><th>Per-source properties</th></tr></thead><tbody>{multi_rows}</tbody></table></div>' if multi_rows else '<p class="muted">None: every entity came from one source.</p>'}
<h3>Source snapshots ({len(snapshots)})</h3>
<p class="muted">The remote sources-service build each index-backed slice read (<code>prov:used</code>). GitHub
gets none by design: it is read live.</p>
{f'<div class="table-wrap"><table><thead><tr><th>Platform</th><th>Version</th><th>IRI</th></tr></thead><tbody>{snap_rows}</tbody></table></div>' if snap_rows else ""}
</section>
"""


def run_section(response: dict[str, Any]) -> str:
    report = response.get("run_report")
    run_graph = (response.get("extraction_run") or {}).get("@graph", [])
    run_rows = "".join(
        f"<tr><td>{esc(type_of(n))}</td><td class=\"mono\">{esc(n.get('@id'))}</td><td>"
        + "; ".join(f"{esc(k)}: {render_cell(v, {})}" for k, v in n.items() if not k.startswith("@"))
        + "</td></tr>"
        for n in run_graph
    )
    parts = [
        '<section id="run"><h2>The run</h2>'
        '<p class="lead">How this graph was produced. <code>extraction_run</code> is the provenance-layer '
        "description; the run report (requested with <code>include_run_report=true</code>) records what "
        "actually executed.</p>",
    ]
    if run_rows:
        parts.append(
            f'<div class="table-wrap"><table><thead><tr><th>Type</th><th>IRI</th><th>Properties</th></tr></thead>'
            f"<tbody>{run_rows}</tbody></table></div>",
        )
    if not isinstance(report, dict):
        parts.append('<p class="muted">No run report in this response.</p></section>')
        return "".join(parts)
    if report.get("status") == "cache_hit":
        parts.append(
            '<div class="callout warn">This response was served from the pipeline cache: the stages below '
            "were not executed by this request, and no new substrate was written.</div>",
        )
    usage = report.get("usage") or {}
    tiles = [
        tile(report.get("status", "?"), "status"),
        tile(report.get("runtime", "?"), "runtime"),
        tile(report.get("source_mode", "?"), "source mode"),
        tile(f"{(report.get('elapsed_ms') or 0) / 1000:.1f}s", "elapsed"),
        tile(usage.get("model_calls", 0), "model calls" + ("" if usage.get("complete", True) else " (incomplete)")),
        tile(len(report.get("retrievals") or []), "retrievals"),
    ]
    parts.append(f'<div class="grid">{"".join(tiles)}</div>')

    stage_rows = []
    for stage in report.get("stages") or []:
        changes = stage.get("changes") or {}
        delta = " ".join(
            f"{sign}{changes.get(key, 0)}"
            for sign, key in (("+", "entities_added"), ("-", "entities_removed"), ("~", "entities_changed"))
            if changes.get(key)
        )
        status = stage.get("status", "")
        css = {"completed": "ok", "failed": "bad", "skipped": ""}.get(status, "warn")
        stage_rows.append(
            f"<tr><td>{esc(stage.get('name'))}</td><td class=\"muted\">{esc(stage.get('phase'))}</td>"
            f'<td><span class="pill {css}">{esc(status)}</span></td>'
            f'<td class="num">{(stage.get("elapsed_ms") or 0):,.0f}</td><td class="mono">{esc(delta)}</td></tr>',
        )
    if stage_rows:
        parts.append(
            '<h3>Stages</h3><p class="muted">Agent generation first, then the post-agent sequence. '
            "Entity deltas compare stage boundaries.</p>"
            '<div class="table-wrap"><table><thead><tr><th>Stage</th><th>Phase</th><th>Status</th>'
            f'<th>ms</th><th>Entities</th></tr></thead><tbody>{"".join(stage_rows)}</tbody></table></div>',
        )
    validations = "".join(
        f"<tr><td>{esc(v.get('name'))}</td><td>{esc(v.get('status'))}</td>"
        f'<td class="num">{esc(v.get("violations", ""))}</td><td class="num">{esc(v.get("warnings", ""))}</td></tr>'
        for v in report.get("validations") or []
        if isinstance(v, dict)
    )
    if validations:
        parts.append(
            '<h3>Validation</h3><p class="muted">Structure, not factual accuracy: a conformant graph can still be wrong.</p>'
            '<div class="table-wrap"><table><thead><tr><th>Check</th><th>Status</th><th>Violations</th>'
            f"<th>Warnings</th></tr></thead><tbody>{validations}</tbody></table></div>",
        )
    services: Counter[tuple[str, str]] = Counter(
        (str(r.get("service", "?")).split(".", 1)[0], str(r.get("status", "?")))
        for r in report.get("retrievals") or []
        if isinstance(r, dict)
    )
    if services:
        svc_rows = "".join(
            f'<tr><td>{esc(s)}</td><td>{esc(st)}</td><td class="num">{n}</td></tr>'
            for (s, st), n in sorted(services.items())
        )
        parts.append(
            "<h3>Retrievals by provider</h3>"
            '<div class="table-wrap"><table><thead><tr><th>Provider</th><th>Status</th><th>Calls</th></tr></thead>'
            f"<tbody>{svc_rows}</tbody></table></div>",
        )
    limitations = "".join(f"<li>{esc(x)}</li>" for x in report.get("limitations") or [])
    if limitations:
        parts.append(f"<details><summary>Report limitations</summary><ul>{limitations}</ul></details>")
    parts.append("</section>")
    return "".join(parts)


def warnings_section(response: dict[str, Any]) -> str:
    warnings = [str(w) for w in response.get("warnings") or []]
    excluded = (response.get("output") or {}).get("excluded_entities") or []
    groups: dict[str, list[str]] = defaultdict(list)
    for warning in warnings:
        prefix = warning.split(":", 1)[0] if ":" in warning[:60] else "other"
        groups[prefix].append(warning)
    group_html = "".join(
        f"<details><summary><b>{esc(prefix)}</b> ({len(items)})</summary><ul>"
        + "".join(f"<li>{esc(w)}</li>" for w in items)
        + "</ul></details>"
        for prefix, items in sorted(groups.items(), key=lambda kv: -len(kv[1]))
    )
    excluded_rows = "".join(
        f"<tr><td>{esc(e.get('entity_type'))}</td>"
        f"<td>{esc(_short(str((e.get('entity') or {}).get('schema:name') or (e.get('entity') or {}).get('id') or '')))}</td>"
        f"<td class=\"muted\">{esc(_short('; '.join(str(r.get('constraint') or r.get('message', '')) for r in as_list(e.get('reason')) if isinstance(r, dict))))}</td></tr>"
        for e in excluded
        if isinstance(e, dict)
    )
    return f"""
<section id="warnings">
<h2>Warnings and exclusions</h2>
<p class="lead">Warnings are how the pipeline reports partial evidence, skipped enrichment and degraded
providers; a run can complete successfully and still be incomplete. Excluded entities failed strict
validation and were kept out of the graph.</p>
{group_html or '<p class="muted">No warnings.</p>'}
<h3>Excluded entities ({len(excluded)})</h3>
{f'<div class="table-wrap"><table><thead><tr><th>Kind</th><th>Entity</th><th>Failed constraint</th></tr></thead><tbody>{excluded_rows}</tbody></table></div>' if excluded_rows else '<p class="muted">None.</p>'}
</section>
"""


def build_page(
    response: dict[str, Any],
    *,
    ontology_href: str | None = None,
    narrative: str | None = None,
) -> str:
    graph = response["output"]["@graph"]
    index = index_graph(graph)
    root = root_id(response, index)
    tables, counts = entity_tables(index, ontology_href)
    stats = response.get("stats") or {}
    report = response.get("run_report") or {}
    source_url = str(response.get("source_url") or "unknown source")
    tiles = "".join(tile(n, t, color_for(t)) for t, n in counts)
    tiles += tile(len(response.get("warnings") or []), "warnings")
    how_to_read = (
        f'<a href="{esc(ontology_href)}">ontology explainer</a>' if ontology_href
        else "ontology explainer (<code>scripts/explain/ontology_page.py</code>)"
    )
    body = f"""
{f'<section id="overview"><h2>Overview</h2><div class="narrative">{narrative}</div></section>' if narrative else ""}
<section id="summary">
<h2>What was extracted</h2>
<p class="lead">GME turned <a href="{esc(source_url)}" rel="noopener">{esc(source_url)}</a> into
{len(index)} entities in the Open Pulse canonical shapes. Classes, properties and identifier
conventions are explained in the {how_to_read}.</p>
<div class="grid">{tiles}</div>
<div class="callout">This page contains personal data collected from public sources (names, ORCID iDs,
platform handles). It was generated locally; check before sharing it outside the team.</div>
</section>
{graph_section(index, root, counts)}
<section id="entities">
<h2>Entities by class</h2>
<p class="lead">One table per class. Columns are the properties present, most common first; references link
to the entity they point at, or out to the web when it is not in this graph.</p>
{tables}
</section>
{substrate_section(response)}
{run_section(response)}
{warnings_section(response)}
"""
    meta = [
        ("type", esc(response.get("detected_type", "?"))),
        ("runtime", esc(report.get("runtime", "?"))),
        ("source mode", esc(response.get("source_mode", "?"))),
        ("run", f"<code>{esc(stats.get('run_id', '?'))}</code>"),
        ("duration", esc(f"{(stats.get('duration_ms') or 0) / 1000:.1f}s")),
    ]
    path = source_url.split("://", 1)[-1].split("/", 1)[-1].strip("/")
    return page(
        title=f"Extraction: {path or source_url}",
        subtitle=f"What git-metadata-extractor found for {source_url}, and how it is shaped.",
        meta=meta,
        toc=[
            *([("overview", "Overview")] if narrative else []),
            ("summary", "Summary"), ("graph-section", "Graph"), ("entities", "Entities"),
            ("substrate", "Substrate"), ("run", "Run"), ("warnings", "Warnings"),
        ],
        body=body,
        footer=f"Generated {esc(now_utc())} by <code>scripts/explain/data_page.py</code>. "
        f"Type colours match the ontology explainer: {', '.join(esc(t) for t in list(TYPE_COLORS)[:4])}, …",
        extra_js=GRAPH_JS,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, help="a /v2/extract response or /v2/jobs/{id} record (JSON)")
    parser.add_argument("--out", type=Path, help="default: data/explain/<input name>.html")
    parser.add_argument("--ontology-href", help="link to an ontology page, e.g. ontology.html")
    parser.add_argument("--narrative", type=Path, help="HTML fragment inserted as an Overview section")
    args = parser.parse_args(argv)
    try:
        response = load_response(args.input)
    except (InputError, json.JSONDecodeError) as error:
        print(f"error: {args.input}: {error}", file=sys.stderr)
        return 2
    narrative = args.narrative.read_text(encoding="utf-8") if args.narrative else None
    html_text = build_page(response, ontology_href=args.ontology_href, narrative=narrative)
    out = args.out or DEFAULT_OUT_DIR / f"{args.input.stem}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_text, encoding="utf-8")
    print(f"wrote {out} ({len(html_text) // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
