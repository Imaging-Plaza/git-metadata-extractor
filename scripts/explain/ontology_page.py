# ruff: noqa: INP001
"""Render a self-contained HTML explainer of the Open Pulse Ontology as GME uses it.

Reads the *prepared* ontology (pinned submodule + `ontology/patches/`, see
`scripts/v2/prepare_ontology.py`) through the same SHACL reader that drives
model generation, so the page describes exactly the shapes the service
validates against — not a hand-maintained copy. Adds what only this
repository knows: the identifier conventions, and the unifier's merge
disposition for each canonical property (`mapping/config/policies/merge.yaml`).

    python scripts/explain/ontology_page.py                       # -> data/explain/ontology.html
    python scripts/explain/ontology_page.py --out /tmp/onto.html --narrative intro.html
    python scripts/explain/ontology_page.py --docs           # -> the published docs copy
    python scripts/explain/ontology_page.py --docs --check   # is that copy current?

`--docs` writes the copy the documentation site publishes
(`docs/architecture/ontology/index.html`). It carries no generation time, so it
changes only when the ontology pin, its patches, the merge policy or this
script change, and it refuses an unprepared ontology. `--check` renders it and
compares instead of writing.

`--narrative` inserts an HTML fragment (for example an audience-specific
introduction) after the header. It is trusted input: it is inserted verbatim.
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
from rdflib import Graph
from rdflib.namespace import DCTERMS, RDFS, SKOS

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "v2"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _html import anchor_id, color_for, esc, now_utc, page, term_link  # noqa: E402
from ontology_reader import (  # noqa: E402
    NodeShape,
    PropertyConstraint,
    _curie,
    read_enumerations,
    read_shapes,
    read_version,
)
from prepare_ontology import (  # noqa: E402
    DEFINITION_FILES,
    ENUMERATION_FILES,
    ONTOLOGY_DIR,
    PATCH_DIR,
    SHAPE_FILES,
)

MERGE_POLICY = REPO_ROOT / "git_metadata_extractor" / "mapping" / "config" / "policies" / "merge.yaml"
DEFAULT_OUT = REPO_ROOT / "data" / "explain" / "ontology.html"
DOCS_OUT = REPO_ROOT / "docs" / "architecture" / "ontology" / "index.html"
#: Diagram width in SVG units. Wider than the boxes need: edge labels near the
#: right-hand column (pulse:hasOrganizationProfile) run past x=1000.
DIAGRAM_W = 1060
LAYERS = ("canonical", "raw", "provenance")

LAYER_TEXT = {
    "canonical": (
        "What <code>/v2/extract</code> returns in <code>output</code>, and what the store-side "
        "unifier writes to <code>urn:pulse:graph:canonical</code>. Shapes are closed: a property "
        "without a slot is a violation. In-request the SHACL gate only warns; store-side an "
        "invalid canonical graph is refused and the previous one keeps answering."
    ),
    "raw": (
        "The substrate: what each source said in one run, one named graph per "
        "<code>pulse:ExtractionOutput</code> (one platform's slice of one run, "
        "<code>urn:pulse:output:&lt;run&gt;:&lt;platform&gt;</code>). Mostly open shapes, so a source can "
        "assert things canonical has no slot for (follower counts, biographies, locations). "
        "Append-only, validated one slice at a time, and violations are reported, never refused. "
        "Returned as <code>substrate</code> when <code>V2_SUBSTRATE_ENABLED=true</code>."
    ),
    "provenance": (
        "Describes the extraction itself: a <code>pulse:ExtractionRun</code> and the "
        "<code>prov:SoftwareAgent</code> that performed it, returned as <code>extraction_run</code>. "
        "Values the unifier <em>chose</em> are annotated in <code>urn:pulse:graph:prov</code> as "
        "RDF-star; no SHACL shape can target a quoted triple, so that graph is never validated."
    ),
}

#: Definitions for the external classes the shapes target; the ontology's own
#: definition files only describe `pulse:` terms.
EXTERNAL_CLASS_TEXT = {
    "schema:Person": "A person (schema.org).",
    "schema:SoftwareSourceCode": "Source code; in Open Pulse, a source repository (schema.org).",
    "schema:ScholarlyArticle": "A scholarly article (schema.org).",
    "schema:Project": "A planned, usually collaborative endeavour, e.g. a funded research project (schema.org).",
    "org:Organization": "An organization: institution, lab, unit or GitHub organization (W3C ORG).",
    "org:Membership": "The relation between a person and an organization, with an optional time interval (W3C ORG).",
    "prov:SoftwareAgent": "A running software agent (W3C PROV).",
}

#: How GME mints the `@id` of each class (AGENTS.md "Identifier conventions"
#: and `canonical_projection.profile_iri`).
ID_CONVENTIONS = {
    "schema:Person": "<code>https://orcid.org/{orcid}</code> when an ORCID iD is known, else "
    "<code>https://github.com/{login}</code>, else <code>urn:pulse:{uuid}</code>",
    "org:Organization": "<code>https://ror.org/{id}</code> when a ROR id is known, else "
    "<code>https://github.com/{handle}</code>, else <code>urn:pulse:{uuid}</code>",
    "schema:SoftwareSourceCode": "<code>https://github.com/{owner}/{name}</code>",
    "schema:ScholarlyArticle": "<code>https://doi.org/{doi}</code> when a DOI is known",
    "org:Membership": "composite <code>{person_id}__{org_id}</code> (double underscore)",
    "pulse:Contribution": "composite <code>{person_id}__{repository_id}</code> (double underscore)",
    "pulse:PlatformProfile": "<code>urn:pulse:profile:{platform}[:{instance}]:{handle}</code>",
    "pulse:OrganizationProfile": "<code>urn:pulse:org-profile:{platform}[:{instance}]:{handle}</code>",
    "pulse:Deposit": "<code>urn:pulse:deposit:{platform}:{internal_id}</code>",
    "pulse:ExtractionRun": "<code>urn:pulse:run:{run_id}</code>",
    "pulse:ExtractionOutput": "<code>urn:pulse:output:{run_id}:{platform}</code> (also the named-graph IRI)",
    "pulse:SourceSnapshot": "<code>urn:pulse:snapshot:{platform}:{version}</code>",
}

DISPOSITION_TEXT = {
    "union": "accumulate every value seen",
    "select": "choose one winner; the choice is recorded in graph:prov",
    "max": "keep the largest value (running totals, latest dates)",
    "min": "keep the smallest value (earliest dates)",
    "per_run": "never reaches canonical; anchors the substrate",
}

#: Hand-placed positions (viewBox units) for the classes the shapes have today.
#: Unknown classes fall back to a row along the bottom, so a new shape still
#: renders, just less prettily.
POSITIONS = {
    "pulse:PlatformProfile": (115, 120),
    "schema:ScholarlyArticle": (500, 60),
    "pulse:Deposit": (850, 60),
    "pulse:Contribution": (345, 235),
    "pulse:OrganizationProfile": (870, 185),
    "schema:Person": (150, 320),
    "schema:SoftwareSourceCode": (500, 320),
    "org:Organization": (850, 320),
    "org:Membership": (380, 450),
    "schema:Project": (690, 450),
    "pulse:ExtractionOutput": (500, 450),
    "pulse:ExtractionRun": (300, 120),
    "prov:SoftwareAgent": (700, 120),
}
BOX_W, BOX_H = 176, 40
#: Self-loops go on top unless that side is crowded by other edges.
LOOP_SIDE = {"org:Organization": "right"}
#: Every raw node points at its ExtractionOutput; drawing those edges hides the rest.
DIAGRAM_SKIP_PATHS = {"pulse:partOfRun"}


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------


def read_definitions() -> dict[str, dict[str, str]]:
    graph = Graph()
    for name in DEFINITION_FILES:
        path = ONTOLOGY_DIR / name
        if path.is_file():
            graph.parse(str(path), format="turtle")
    terms: dict[str, dict[str, str]] = {}
    for subject in set(graph.subjects()):
        curie = _curie(subject)
        if not curie:
            continue
        label = graph.value(subject, SKOS.prefLabel) or graph.value(subject, RDFS.label)
        definition = graph.value(subject, SKOS.definition) or graph.value(subject, RDFS.comment)
        if label or definition:
            terms[curie] = {"label": str(label or ""), "definition": str(definition or "")}
    abstract = next(iter(graph.objects(None, DCTERMS.abstract)), None)
    if abstract is not None:
        terms["__abstract__"] = {"label": "", "definition": str(abstract)}
    return terms


def read_merge_policy() -> dict[str, Any]:
    if not MERGE_POLICY.is_file():
        return {}
    return yaml.safe_load(MERGE_POLICY.read_text(encoding="utf-8")) or {}


def ontology_status() -> tuple[str, list[str], str | None]:
    """(pinned SHA, applied patch names, problem or None)."""
    # The index, like prepare_ontology.pinned_sha: a re-pin is staged before it
    # is committed, and the page written then must name the new pin.
    pin = subprocess.run(
        ["git", "ls-files", "--stage", "vendor/open-pulse-ontology"],  # noqa: S607
        cwd=REPO_ROOT, capture_output=True, text=True, check=False,
    ).stdout.split()
    sha = pin[1][:12] if len(pin) > 1 else "unknown"
    patch_names = sorted(p.name for p in PATCH_DIR.glob("*.patch"))
    check = subprocess.run(  # noqa: S603
        [sys.executable, str(REPO_ROOT / "scripts" / "v2" / "prepare_ontology.py"), "--check"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=False,
    )
    problem = None if check.returncode == 0 else (check.stderr or check.stdout).strip()[-600:]
    return sha, patch_names, problem


# --------------------------------------------------------------------------
# diagrams
# --------------------------------------------------------------------------


def _targets(prop: PropertyConstraint) -> list[str]:
    if prop.node_class:
        return [prop.node_class]
    return list(prop.class_alternatives)


def _clip(cx: float, cy: float, tx: float, ty: float) -> tuple[float, float]:
    """Where the segment from a box centre towards (tx, ty) leaves the box."""
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    scale = min(
        (BOX_W / 2) / abs(dx) if dx else math.inf,
        (BOX_H / 2) / abs(dy) if dy else math.inf,
    )
    return cx + dx * scale, cy + dy * scale


def _layout(classes: list[str]) -> tuple[dict[str, tuple[float, float]], int]:
    """Hand-placed positions, plus a bottom grid for classes not placed by hand."""
    positions: dict[str, tuple[float, float]] = dict(POSITIONS)
    extra = [c for c in classes if c not in positions]
    if not extra:
        return positions, 510
    per_row = 5
    for i, cls in enumerate(extra):
        row, col = divmod(i, per_row)
        positions[cls] = (110 + col * 195, 560 + row * 80)
    return positions, 560 + (len(extra) - 1) // per_row * 80 + 50


def _collect_edges(
    shapes: list[NodeShape], positions: dict[str, tuple[float, float]],
) -> tuple[dict[tuple[str, str], list[str]], dict[str, list[str]]]:
    """Reference properties grouped by (source class, target class), and self-loops."""
    edges: dict[tuple[str, str], list[str]] = {}
    self_loops: dict[str, list[str]] = {}
    for shape in shapes:
        for prop in shape.properties:
            if prop.path in DIAGRAM_SKIP_PATHS:
                continue
            for target in _targets(prop):
                if target == shape.target_class:
                    self_loops.setdefault(target, []).append(prop.path)
                elif target in positions:
                    edges.setdefault((shape.target_class, target), []).append(prop.path)
    return edges, self_loops


def _edge_svg(  # noqa: PLR0913 - geometry inputs, all keyword-visible at the call site
    source: str, target: str, paths: list[str], positions: dict[str, tuple[float, float]],
    *, reverse: bool, layer: str,
) -> str:
    (sx, sy), (tx, ty) = positions[source], positions[target]
    # Bend opposite-direction pairs apart so both stay readable, and put each
    # label on the outside of its bulge so the paired labels separate too.
    nx, ny = -(ty - sy), tx - sx
    length = math.hypot(nx, ny) or 1
    bend = 34 if reverse else 0
    mx, my = (sx + tx) / 2 + nx / length * bend, (sy + ty) / 2 + ny / length * bend
    side = nx / length if reverse else 0
    anchor = "end" if side < -0.3 else "start" if side > 0.3 else "middle"  # noqa: PLR2004
    x1, y1 = _clip(sx, sy, mx, my)
    x2, y2 = _clip(tx, ty, mx, my)
    label = ", ".join(sorted(set(paths)))
    short = label if len(label) <= 44 else label[:42] + "…"  # noqa: PLR2004
    lx, ly = 0.25 * x1 + 0.5 * mx + 0.25 * x2, 0.25 * y1 + 0.5 * my + 0.25 * y2
    cls = f"edge-{anchor_id(source)} edge-{anchor_id(target)}"
    return (
        f'<path class="edge {cls}" d="M{x1:.1f},{y1:.1f} Q{mx:.1f},{my:.1f} {x2:.1f},{y2:.1f}" '
        f'marker-end="url(#arrow-{layer})"><title>{esc(source)} → {esc(target)}: {esc(label)}</title></path>'
        f'<text class="edge-label {cls}" x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}">{esc(short)}</text>'
    )


def _loop_svg(cls_name: str, paths: list[str], position: tuple[float, float], layer: str) -> str:
    x, y = position
    loop_cls = f"edge-{anchor_id(cls_name)}"
    label = esc(", ".join(sorted(set(paths))))
    if LOOP_SIDE.get(cls_name) == "right":
        right = x + BOX_W / 2
        path = f"M{right},{y - 10} C{right + 45},{y - 34} {right + 45},{y + 34} {right},{y + 10}"
        text = f'x="{right + 40}" y="{y + 44}" text-anchor="end"'
    else:
        top = y - BOX_H / 2
        path = f"M{x - 30},{top} C{x - 40},{top - 40} {x + 40},{top - 40} {x + 30},{top}"
        text = f'x="{x}" y="{top - 30}" text-anchor="middle"'
    return (
        f'<path class="edge {loop_cls}" d="{path}" marker-end="url(#arrow-{layer})">'
        f"<title>{esc(cls_name)} → itself</title></path>"
        f'<text class="edge-label {loop_cls}" {text}>{label}</text>'
    )


def class_diagram(shapes: list[NodeShape], layer: str) -> str:
    classes = [s.target_class for s in shapes]
    positions, height = _layout(classes)
    shape_by_class = {s.target_class: s for s in shapes}
    edges, self_loops = _collect_edges(shapes, positions)

    parts: list[str] = [
        f'<svg class="diagram" id="diagram-{layer}" viewBox="0 0 {DIAGRAM_W} {height}" role="img" '
        f'aria-label="{esc(layer)} classes and the properties that link them">',
        '<defs><marker id="arrow-' + layer + '" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0,0 L10,5 L0,10 z" fill="currentColor" style="color:var(--muted)"/></marker></defs>',
    ]
    parts.extend(
        _edge_svg(source, target, paths, positions, reverse=(target, source) in edges, layer=layer)
        for (source, target), paths in sorted(edges.items())
    )
    parts.extend(_loop_svg(c, paths, positions[c], layer) for c, paths in self_loops.items())
    for cls_name in classes:
        x, y = positions[cls_name]
        shape = shape_by_class[cls_name]
        color = color_for(cls_name)
        parts.append(
            f'<g class="node" data-class="{esc(anchor_id(cls_name))}" '
            f'data-href="#{esc(anchor_id("shape", layer, shape.local_name))}">'
            f'<rect x="{x - BOX_W / 2}" y="{y - BOX_H / 2}" width="{BOX_W}" height="{BOX_H}" rx="8" '
            f'fill="{color}22" stroke="{color}"/>'
            f'<text x="{x}" y="{y + 4}" text-anchor="middle">{esc(cls_name)}</text>'
            f"<title>{esc(shape.local_name)} — click for the shape</title></g>",
        )
    parts.append("</svg>")
    return "".join(parts)


FLOW_SVG = """
<svg class="diagram" viewBox="0 0 1100 270" role="img" aria-label="How data flows through the three layers">
<defs><marker id="flow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
<path d="M0,0 L10,5 L0,10 z" fill="currentColor" style="color:var(--muted)"/></marker></defs>
<g>
<rect x="10" y="100" width="150" height="74" rx="8" fill="#8a8f9822" stroke="#8a8f98"/>
<text x="85" y="124" text-anchor="middle" font-weight="600">Providers</text>
<text x="85" y="143" text-anchor="middle">GitHub · GIMIE · ORCID</text>
<text x="85" y="160" text-anchor="middle">ROR · Infoscience · sources</text>
<rect x="190" y="100" width="150" height="74" rx="8" fill="#8a8f9822" stroke="#8a8f98"/>
<text x="265" y="124" text-anchor="middle" font-weight="600">Agent generation</text>
<text x="265" y="143" text-anchor="middle">rule_based · hybrid · llm</text>
<text x="265" y="160" text-anchor="middle">PLAN_BY_TYPE</text>
<rect x="370" y="100" width="160" height="74" rx="8" fill="#8a8f9822" stroke="#8a8f98"/>
<text x="450" y="124" text-anchor="middle" font-weight="600">Post-agent stages</text>
<text x="450" y="143" text-anchor="middle">reconcile · resolve · validate</text>
<text x="450" y="160" text-anchor="middle">v2 intermediate graph</text>
<rect x="570" y="14" width="200" height="62" rx="8" fill="#2f6fde22" stroke="#2f6fde"/>
<text x="670" y="38" text-anchor="middle" font-weight="600">canonical_projection</text>
<text x="670" y="58" text-anchor="middle">→ output (canonical shapes)</text>
<rect x="570" y="106" width="200" height="62" rx="8" fill="#d9761a22" stroke="#d9761a"/>
<text x="670" y="130" text-anchor="middle" font-weight="600">substrate_projection</text>
<text x="670" y="150" text-anchor="middle">→ substrate (raw, per source)</text>
<rect x="570" y="198" width="200" height="62" rx="8" fill="#6b7a8f22" stroke="#6b7a8f"/>
<text x="670" y="222" text-anchor="middle" font-weight="600">extraction_run</text>
<text x="670" y="242" text-anchor="middle">→ ExtractionRun + agent</text>
<rect x="810" y="106" width="110" height="62" rx="8" fill="#8a8f9822" stroke="#8a8f98"/>
<text x="865" y="130" text-anchor="middle" font-weight="600">Oxigraph</text>
<text x="865" y="150" text-anchor="middle">substrate_write</text>
<rect x="950" y="60" width="140" height="154" rx="8" fill="#2f6fde22" stroke="#2f6fde"/>
<text x="1020" y="88" text-anchor="middle" font-weight="600">unify.py</text>
<text x="1020" y="118" text-anchor="middle">graph:canonical</text>
<text x="1020" y="136" text-anchor="middle">(replaced each pass)</text>
<text x="1020" y="166" text-anchor="middle">graph:prov</text>
<text x="1020" y="184" text-anchor="middle">(RDF-star, upserted)</text>
</g>
<g class="edge-flow" stroke="var(--muted)" fill="none" stroke-width="1.4" marker-end="url(#flow-arrow)">
<path d="M160,137 L188,137"/><path d="M340,137 L368,137"/>
<path d="M530,125 C550,100 550,45 568,45"/><path d="M530,137 L568,137"/>
<path d="M530,150 C550,175 550,229 568,229"/>
<path d="M770,137 L808,137"/><path d="M770,229 C795,229 840,200 860,170"/>
<path d="M920,137 L948,137"/>
</g>
<text x="670" y="94" text-anchor="middle" class="muted" style="fill:var(--muted);font-size:11px">gated: V2_SUBSTRATE_ENABLED</text>
</svg>
"""

DIAGRAM_JS = """
document.querySelectorAll('svg.diagram .node').forEach(function (node) {
  var svg = node.closest('svg');
  var cls = 'edge-' + node.dataset.class;
  node.addEventListener('mouseenter', function () {
    svg.classList.add('focus'); node.classList.add('hl');
    svg.querySelectorAll('.' + CSS.escape(cls)).forEach(function (e) { e.classList.add('hl'); });
    svg.querySelectorAll('.node').forEach(function (n) {
      svg.querySelectorAll('.' + CSS.escape(cls) + '.edge-' + CSS.escape(n.dataset.class)).length && n.classList.add('hl');
    });
  });
  node.addEventListener('mouseleave', function () {
    svg.classList.remove('focus');
    svg.querySelectorAll('.hl').forEach(function (e) { e.classList.remove('hl'); });
  });
  node.addEventListener('click', function () { location.hash = node.dataset.href; });
});
document.querySelectorAll('input[data-filter]').forEach(function (input) {
  input.addEventListener('input', function () {
    var q = input.value.trim().toLowerCase();
    document.querySelectorAll(input.dataset.filter).forEach(function (row) {
      row.hidden = q && row.textContent.toLowerCase().indexOf(q) === -1;
    });
  });
});
"""


# --------------------------------------------------------------------------
# sections
# --------------------------------------------------------------------------


def _value_cell(prop: PropertyConstraint, layer_classes: dict[str, str]) -> str:
    def class_ref(curie: str) -> str:
        href = layer_classes.get(curie)
        swatch = f'<span class="swatch" style="background:{color_for(curie)}"></span> '
        return f'{swatch}<a href="#{esc(href)}">{esc(curie)}</a>' if href else swatch + term_link(curie)

    bits: list[str] = []
    if prop.node_class:
        bits.append(class_ref(prop.node_class))
    if prop.class_alternatives:
        bits.append(" | ".join(class_ref(c) for c in prop.class_alternatives))
    if prop.datatype:
        bits.append(term_link(prop.datatype))
    if prop.node_kind and not bits:
        bits.append(f'<span class="muted">any {esc(prop.node_kind)}</span>')
    if prop.pattern:
        bits.append(f'<br><span class="muted">pattern</span> <code>{esc(prop.pattern)}</code>')
    return " ".join(bits) or '<span class="muted">unconstrained</span>'


def _cardinality(prop: PropertyConstraint) -> str:
    upper = "*" if prop.max_count is None else str(prop.max_count)
    text = f"{prop.min_count or 0}..{upper}"
    return f'<span class="pill {"accent" if prop.required else ""}" title="min..max">{esc(text)}</span>'


def merge_disposition(prop: PropertyConstraint, dispositions: dict[str, str], per_run: set[str]) -> str:
    """Mirror `unify.policy.MergePolicy.disposition` for display.

    A cap (`sh:maxCount 1`) defaults to `select` and overrides a `union` entry,
    because unioning a capped property would write a graph the closed shapes reject.
    """
    if prop.path in per_run:
        return "per_run"
    explicit = dispositions.get(prop.path, "")
    if prop.single_valued and explicit in {"", "union"}:
        return "select"
    return explicit


def shape_card(
    shape: NodeShape,
    layer: str,
    definitions: dict[str, dict[str, str]],
    layer_classes: dict[str, str],
    policy: dict[str, Any],
) -> str:
    cls = shape.target_class
    definition = definitions.get(cls, {}).get("definition") or EXTERNAL_CLASS_TEXT.get(cls, "")
    pills = [
        f'<span class="pill {"warn" if not shape.closed else ""}">{"closed" if shape.closed else "open"}</span>',
        f'<span class="pill">{len(shape.properties)} properties</span>',
    ]
    lines: list[str] = []
    if definition:
        lines.append(f"<p>{esc(definition)}</p>")
    if cls in ID_CONVENTIONS:
        lines.append(f'<p><span class="muted">GME <code>@id</code>:</span> {ID_CONVENTIONS[cls]}</p>')
    if shape.identity_alternatives:
        options = " <b>or</b> ".join(
            " + ".join(term_link(p) for p in alternative) for alternative in shape.identity_alternatives
        )
        lines.append(f'<p><span class="muted">Must carry at least one identity:</span> {options}</p>')
    resolver = (policy.get("resolvers") or {}).get(cls) if layer == "canonical" else None
    if resolver:
        keys = ", ".join(term_link(k) for k in resolver.get("match_keys", []))
        same_as = resolver.get("same_as")
        matched = (
            f'<span class="muted">Unifier matches records on</span> {keys}'
            if keys
            else '<span class="muted">Unifier matches records by</span> <code>@id</code> only'
        )
        lines.append(
            f"<p>{matched}"
            + (f"; divergent ids are linked with {term_link(same_as)}" if same_as else "")
            + ".</p>",
        )

    dispositions = policy.get("dispositions") or {}
    per_run = set(policy.get("per_run_properties") or [])
    show_merge = layer == "canonical"
    rows: list[str] = []
    for prop in shape.properties:
        prop_def = prop.description or definitions.get(prop.path, {}).get("definition", "")
        merge = ""
        if show_merge:
            disposition = merge_disposition(prop, dispositions, per_run)
            merge = (
                f'<span class="pill" title="{esc(DISPOSITION_TEXT.get(disposition, ""))}">'
                f"{esc(disposition)}</span>"
                if disposition else ""
            )
        rows.append(
            f'<tr class="prop-row"><td>{term_link(prop.path)}</td><td>{_cardinality(prop)}</td>'
            f"<td>{_value_cell(prop, layer_classes)}</td>"
            + (f"<td>{merge}</td>" if show_merge else "")
            + f'<td class="muted">{esc(prop_def)}</td></tr>',
        )
    head = "<th>Property</th><th>Card.</th><th>Value</th>" + ("<th>Unifier</th>" if show_merge else "")
    table = (
        f'<div class="table-wrap"><table><thead><tr>{head}<th>Meaning</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )
    if shape.ignored_properties:
        lines.append(
            '<p class="muted">Closed, but ignores: '
            + ", ".join(term_link(p) for p in shape.ignored_properties)
            + "</p>",
        )
    return (
        f'<div class="card" id="{esc(anchor_id("shape", layer, shape.local_name))}">'
        f'<h3><span class="swatch" style="background:{color_for(cls)}"></span>{esc(shape.local_name)} '
        f'<span class="muted">→</span> {term_link(cls)} {"".join(pills)}</h3>'
        f'{"".join(lines)}{table}</div>'
    )


def layer_panel(
    layer: str,
    shapes: list[NodeShape],
    definitions: dict[str, dict[str, str]],
    policy: dict[str, Any],
    *,
    hidden: bool,
) -> str:
    layer_classes = {s.target_class: anchor_id("shape", layer, s.local_name) for s in shapes}
    note = (
        '<p class="muted">Edges for <code>pulse:partOfRun</code> (every raw node → its '
        "ExtractionOutput) are omitted from the diagram.</p>"
        if layer == "raw" else ""
    )
    cards = "".join(shape_card(s, layer, definitions, layer_classes, policy) for s in shapes)
    return (
        f'<div id="layer-{layer}" {"hidden" if hidden else ""}>'
        f'<div class="callout">{LAYER_TEXT[layer]}</div>'
        f'<div class="card">{class_diagram(shapes, layer)}'
        f'<p class="muted">Hover a class to highlight its links; click it to jump to its shape.</p>{note}</div>'
        f"{cards}</div>"
    )


def enumerations_section(enumerations: list[Any]) -> str:
    rows: list[str] = []
    for enum in enumerations:
        items = "".join(
            f'<li class="enum-{esc(enum.local_name)}"><code>{esc(m)}</code> {esc(enum.labels.get(m, ""))}</li>'
            for m in enum.members
        )
        search = (
            f'<input type="search" placeholder="Filter {len(enum.members)} members…" '
            f'data-filter=".enum-{esc(enum.local_name)}" aria-label="Filter {esc(enum.local_name)}">'
            if len(enum.members) > 40 else ""  # noqa: PLR2004
        )
        rows.append(
            f'<div class="card" id="{esc(anchor_id("enum", enum.local_name))}">'
            f'<h3>{term_link(enum.curie)} <span class="pill">{len(enum.members)} members</span></h3>'
            + (f"<p>{esc(enum.definition)}</p>" if enum.definition else "")
            + f"<details><summary>Members</summary>{search}"
            f'<ul style="columns: 2 280px; margin: 8px 0 0; padding-left: 18px">{items}</ul></details></div>',
        )
    return "".join(rows)


def build_page(narrative: str | None = None, *, stable: bool = False) -> str:
    """The page; `stable` leaves out the generation time (the published docs copy)."""
    shapes = {layer: read_shapes(ONTOLOGY_DIR / SHAPE_FILES[layer]) for layer in LAYERS}
    enumerations = read_enumerations([ONTOLOGY_DIR / f for f in ENUMERATION_FILES])
    definitions = read_definitions()
    policy = read_merge_policy()
    version = read_version(ONTOLOGY_DIR / DEFINITION_FILES[0]) or "unknown"
    sha, patch_names, problem = ontology_status()

    counts = "".join(
        f'<div class="tile"><div class="n">{len(shapes[layer])}</div><div class="l">{layer} shapes</div></div>'
        for layer in LAYERS
    )
    counts += (
        f'<div class="tile"><div class="n">{len(enumerations)}</div><div class="l">enumerations</div></div>'
        f'<div class="tile"><div class="n">{sum(len(s.properties) for s in shapes["canonical"])}</div>'
        '<div class="l">canonical property slots</div></div>'
    )
    abstract = definitions.get("__abstract__", {}).get("definition", "")
    warning = (
        f'<div class="callout warn"><b>The ontology is not in its prepared state.</b> '
        f"This page may not match what the service validates. Run "
        f"<code>python scripts/v2/prepare_ontology.py</code>.<br><code>{esc(problem)}</code></div>"
        if problem else ""
    )
    tabs = "".join(
        f'<button type="button" data-tab="layer-{layer}" aria-selected="{str(layer == "canonical").lower()}">'
        f"{layer} ({len(shapes[layer])})</button>"
        for layer in LAYERS
    )
    panels = "".join(
        layer_panel(layer, shapes[layer], definitions, policy, hidden=layer != "canonical") for layer in LAYERS
    )
    dispositions = "".join(
        f"<tr><td><code>{esc(k)}</code></td><td>{esc(v)}</td></tr>" for k, v in DISPOSITION_TEXT.items()
    )
    body = f"""
{warning}
{f'<section id="overview"><h2>Overview</h2><div class="narrative">{narrative}</div></section>' if narrative else ""}
<section id="layers">
<h2>Three layers, one flow</h2>
<p class="lead">{esc(abstract)} GME validates every extraction against the SHACL shapes below.
The same reconciled intermediate is projected twice: into the closed <b>canonical</b> shapes for the API
response, and (opt-in) into the open <b>raw</b> shapes, one named graph per source. The unifier later rebuilds
canonical from the accumulated raw layer.</p>
<div class="grid">{counts}</div>
<div class="card" style="margin-top:14px">{FLOW_SVG}</div>
</section>
<section id="shapes">
<h2>Shapes by layer</h2>
<p class="lead">Each card is one <code>sh:NodeShape</code>: the class it targets, its properties with
cardinality and value type, and how GME identifies it. Highlighted cardinalities are required.</p>
<input type="search" placeholder="Filter properties in every layer…" data-filter=".prop-row" aria-label="Filter properties">
<div class="tabs" data-tabs>{tabs}</div>
{panels}
</section>
<section id="unifier">
<h2>How the unifier merges</h2>
<p class="lead">The shapes alone cannot say whether a multi-valued property should accumulate or pick a
winner (<code>schema:name</code> and <code>pulse:owns</code> both lack <code>sh:maxCount</code>), so
<code>mapping/config/policies/merge.yaml</code> declares it. The canonical cards show each property's disposition.</p>
<div class="table-wrap"><table><thead><tr><th>Disposition</th><th>Meaning</th></tr></thead>
<tbody>{dispositions}</tbody></table></div>
</section>
<section id="enumerations">
<h2>Enumerations</h2>
<p class="lead">Controlled vocabularies, merged across the canonical and raw files (the raw file extends some).</p>
{enumerations_section(enumerations)}
</section>
"""
    generated = "" if stable else f" {esc(now_utc())}"
    footer = (
        f"Generated{generated} by <code>scripts/explain/ontology_page.py</code> from "
        f"<code>vendor/open-pulse-ontology</code> @ <code>{esc(sha)}</code>"
        + (f" + patches {', '.join(f'<code>{esc(p)}</code>' for p in patch_names)}" if patch_names else "")
        + f" and <code>{esc(MERGE_POLICY.relative_to(REPO_ROOT).as_posix())}</code>."
    )
    return page(
        title="Open Pulse Ontology",
        subtitle="The classes, shapes and vocabularies git-metadata-extractor validates against, layer by layer.",
        meta=[
            ("version", esc(version)),
            ("ontology pin", f"<code>{esc(sha)}</code>"),
            ("patches", esc(len(patch_names))),
            *([] if stable else [("generated", esc(now_utc()))]),
        ],
        toc=[
            *([("overview", "Overview")] if narrative else []),
            ("layers", "Layers"),
            ("shapes", "Shapes"),
            ("unifier", "Unifier"),
            ("enumerations", "Enumerations"),
        ],
        body=body,
        footer=footer,
        extra_js=DIAGRAM_JS,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--narrative", type=Path, help="HTML fragment inserted as an Overview section")
    parser.add_argument(
        "--docs",
        action="store_true",
        help=f"write the published copy, {DOCS_OUT.relative_to(REPO_ROOT).as_posix()}",
    )
    parser.add_argument("--check", action="store_true", help="with --docs: compare instead of writing; exit 1 if stale")
    args = parser.parse_args(argv)
    if args.check and not args.docs:
        parser.error("--check needs --docs")
    if args.docs and (args.narrative or args.out != DEFAULT_OUT):
        parser.error("--docs writes the published copy: no --out or --narrative")
    if not ONTOLOGY_DIR.is_dir():
        print(
            "error: ontology submodule missing; run `git submodule update --init --recursive` "
            "and `python scripts/v2/prepare_ontology.py`",
            file=sys.stderr,
        )
        return 2
    if args.docs:
        return _docs_copy(check=args.check)
    narrative = args.narrative.read_text(encoding="utf-8") if args.narrative else None
    html_text = build_page(narrative)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html_text, encoding="utf-8")
    print(f"wrote {args.out} ({len(html_text) // 1024} KiB)")
    return 0


def _docs_copy(*, check: bool) -> int:
    """Write, or with `check` compare, the copy the documentation publishes."""
    problem = ontology_status()[2]
    if problem:
        print(
            f"error: the ontology is not prepared; run scripts/v2/prepare_ontology.py\n{problem}",
            file=sys.stderr,
        )
        return 2
    html_text = build_page(stable=True)
    target = DOCS_OUT.relative_to(REPO_ROOT).as_posix()
    if check:
        current = DOCS_OUT.read_text(encoding="utf-8") if DOCS_OUT.is_file() else None
        if current != html_text:
            print(f"{target} is out of date: run `just docs-ontology`", file=sys.stderr)
            return 1
        print(f"{target} is current")
        return 0
    DOCS_OUT.parent.mkdir(parents=True, exist_ok=True)
    DOCS_OUT.write_text(html_text, encoding="utf-8", newline="\n")
    print(f"wrote {target} ({len(html_text) // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
