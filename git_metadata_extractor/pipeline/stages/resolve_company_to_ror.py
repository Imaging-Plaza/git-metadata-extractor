"""Stage: resolve ``_company`` strings to ROR ids and materialise the
result as proper ``org:Membership`` + ``org:Organization`` entities on
``reconciled.entities`` and link each Membership from its Person — affiliation
without evidence is modelled as a Membership pointing to an Org, per
the v2 ontology. The stage does NOT emit a bare ``schema:affiliation``
triple on Person (that property isn't in the Open Pulse ontology).

Why this stage exists
---------------------
``reconciliation.py`` correctly requires *either* role/dates *or* an
ORCID-on-Person + ROR-on-Org authority anchor before it materialises a
``Membership`` from raw agent output (this prevents the "Statistics
Botswana"-class false positives that bit us in v1). The downstream
``refine_with_llm`` rescue pass can rescue some dropped memberships,
but only when the README/CITATION text verbatim names the person + org.

That leaves a huge class of legitimate, evidence-free affiliations on
the floor: any GitHub user who writes ``company: Google`` (or any
variant — ``@google``, ``Google Inc.``, ``Google Brain``) and does not
also publish an ORCID iD ends up with **no** institutional link in the
graph, even though ROR confidently resolves the string.

This stage closes that gap by materialising Memberships when the GME's
own ``search_ror`` skill returns a single high-confidence research-org
candidate. The Memberships carry no ``org:role`` and no dates — that's
honest (we have no evidence), and downstream consumers that need
provenance can read ``_source`` (internal-only, stripped at output by
default).

Decision rule
-------------
Accept the top-1 ROR hit when ALL of:
  - the record's own name, alias or acronym appears in the query: a hit the
    semantic search finds similar is not named by the text, however high it
    scores; a text that is only the record's country names the country
    ("From Tokyo, Japan" is not the Research Institute of Japan), AND
  - top-1 score >= ``MIN_SCORE`` (default 0.55). An ``@handle`` needs
    ``UNCONFIRMED_MIN_SCORE`` (default 0.68): a handle that merely contains an
    institution's name is not that institution, AND
  - top-1 types intersect ``ACCEPTED_TYPES`` (company / education /
    funder / facility / government / nonprofit), AND
  - the record is the kind of organisation the query names, if it names one:
    "Universität Heidelberg" is a university, not a company, AND
  - EITHER (a) score gap to top-2 >= ``MIN_GAP`` (default 0.02),
    OR (b) top-1's name with the country qualifier stripped matches
    the query string exactly (the "OpenAI / ETH Zurich override" —
    rescues canonical orgs surrounded by siblings).

An acronym is often shared: ``SDSC`` is both the San Diego Supercomputer
Center and the Swiss Data Science Center, and the search score cannot tell
them apart. When several hits carry the acronym the query used, the holder
is the only one at the person's location, else the only one already in the
repository's graph, else the top hit when it outscores every other holder by
``SHARED_ACRONYM_LEAD`` and the location names none of them. Otherwise
nothing is accepted.

Reject every query whose canonical form is in ``NON_ORG_KEYS``
(``freelance``, ``self``, ``https``, …) before issuing a search.

The cross-encoder reranker is **off by default**. For single-word
company queries it hurts: the reranker over-weights semantic
similarity and promotes Calico / GamesThatWork over the literal
match.

Output shape
------------
For each accepted resolution the stage pushes:

  * one minimal Organization entity to ``reconciled.entities['organizations']``
    (id = ROR URL, type = ``org:Organization``, idSource = ``pulse:ror``,
    schema:name = ROR's display name) when the ROR URL isn't already
    represented in the graph;
  * one Membership entity to ``reconciled.entities['memberships']``
    (id = ``{personId}__{rorURL}``, type = ``org:Membership``,
    org:organization = ROR URL, org:role / time:hasBeginning /
    time:hasEnd = None) when the same composite isn't already present.
  * its id in the Person's ``org:hasMembership`` list, including when the
    Membership already exists but its inverse link is missing.

These writes are idempotent — re-running the stage on a graph that
already contains its earlier output is a no-op.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from pydantic import Field

from git_metadata_extractor.agents.models import generate_uuid
from git_metadata_extractor.canonicalization.github import (
    find_at_handles,
    github_account_iri,
    github_org_iri,
)
from git_metadata_extractor.canonicalization.organization_evidence import (
    organization_kind_conflict,
    organization_name_matches,
)
from git_metadata_extractor.mapping import load_policy
from git_metadata_extractor.models import InternalModel
from git_metadata_extractor.pipeline.stages.reconciliation import (
    _affiliation_text_key,
    normalize_organization_identifiers,
    organization_is_anchored,
    person_company_text,
    repoint_memberships,
    self_declared_membership_evidence,
)
from git_metadata_extractor.providers.ror_rag import (
    RorRagProvider,
    build_default_provider,
)

if TYPE_CHECKING:
    from git_metadata_extractor.pipeline.stages.reconciliation import ReconciledEntities

logger = logging.getLogger(__name__)


# Tunable thresholds — exposed as module constants so they can be
# overridden via env vars in a follow-up commit if needed.
MIN_SCORE: float = 0.55
UNCONFIRMED_MIN_SCORE: float = 0.68
MIN_GAP: float = 0.02
# Wide enough for every holder of a shared acronym to show up.
SEARCH_TOP_K: int = 10
# How far the best-known holder of a shared acronym must outscore the others
# to be taken without other evidence (CNRS in France, not in Lebanon).
SHARED_ACRONYM_LEAD: float = 0.05
ACCEPTED_TYPES: frozenset[str] = frozenset(
    {"company", "education", "funder", "facility", "government", "nonprofit"},
)
NON_ORG_KEYS: frozenset[str] = frozenset({
    "freelance", "self-employed", "independent", "self",
    "remote", "home", "unemployed", "retired",
    "various", "multiple", "https",
})

# Source tag stamped on `_source` for every Membership/Org this stage
# generates, so downstream consumers (the critic, refine_with_llm,
# the SHACL gate's logs) can distinguish resolver output from
# text-extracted entities. Internal-only — `_drop_internal_keys` strips
# it before strict validation + JSON-LD output by default.
STAGE_SOURCE_TAG = "resolve_company_to_ror"

# The Person dict carries the company under different keys depending on
# where in the pipeline we run. In-pipeline (between reconciliation and
# the LLM critic) it's the rule-based agent's `_company`. The
# `gme-internal:` prefixed form lands later in `jsonld_build`. The
# full IRI is only present in post-hoc SPARQL queries against the
# already-expanded JSON-LD graph. We read whichever is set.
COMPANY_KEYS: tuple[str, ...] = (
    "_company",
    "gme-internal:company",
    "https://openpulse.science/git-metadata-extractor#company",
)
# Back-compat alias for callers that imported this name from the
# pre-fix version of the module.
GME_INTERNAL_COMPANY = COMPANY_KEYS[2]


LOCATION_KEYS: tuple[str, ...] = ("_location", "gme-internal:location", "location")


def _read_location(person: dict[str, Any]) -> str | None:
    """Return the free-text location of the person's profile, if any."""
    for key in LOCATION_KEYS:
        value = person.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _read_company(person: dict[str, Any]) -> Any:
    """Return the first non-empty company value across every key shape
    the Person dict might carry it under (see ``COMPANY_KEYS``)."""
    for key in COMPANY_KEYS:
        value = person.get(key)
        if value:
            return value
    return None


# `_company` / `_bio` are free text that often name an affiliation with a
# GitHub `@handle` (e.g. company "@google-deepmind", bio "PhD @ucl, now @huggingface").
# An @handle is far more reliably an *organization* via a GitHub lookup than via
# free-text ROR search — and once linked as a github org it resolves to ROR
# through the web-domain cascade. We mine both fields for @handles and check
# each against GitHub.
BIO_KEYS: tuple[str, ...] = ("_bio", "_orcid_biography", "_profile_readme")
def _extract_at_handles(person: dict[str, Any]) -> list[str]:
    """Collect distinct `@handle` mentions from the person's company + bio
    free-text fields, preserving first-seen order (lowercased)."""
    texts: list[str] = []
    company = _read_company(person)
    if isinstance(company, str):
        texts.append(company)
    elif isinstance(company, list):
        texts.extend(c for c in company if isinstance(c, str))
    for key in BIO_KEYS:
        value = person.get(key)
        if isinstance(value, str):
            texts.append(value)
    seen: set[str] = set()
    handles: list[str] = []
    for text in texts:
        # Standalone mentions only: `simple-icons@3.1.0` in a README image
        # URL once made the GitHub organization "3" an employer.
        for found in find_at_handles(text):
            handle = found.lower()
            if handle not in seen:
                seen.add(handle)
                handles.append(handle)
    return handles


def _github_org_iri_and_name(
    github_provider: Any,
    handle: str,
    cache: dict[str, tuple[str, str] | None],
) -> tuple[str, str] | None:
    """If `handle` is a GitHub *organization*, return its canonical handle IRI
    and display name; otherwise None. Cached per handle. Mirrors the
    `validate_org_github_handles` check (`type` or `account_type` is
    Organization)."""
    if handle in cache:
        return cache[handle]
    result: tuple[str, str] | None = None
    try:
        data = github_provider.get_user(handle)
    except Exception:  # noqa: BLE001 — provider/network hiccup → treat as unknown
        data = None
    # The REST payload says `type`; the provider's `GitHubUserMetadata` dump
    # says `account_type`. Reading only `type` silently skipped every handle.
    account_type = (data.get("type") or data.get("account_type")) if isinstance(data, dict) else None
    if isinstance(account_type, str) and account_type.lower() == "organization":
        # The handle value keeps the spelling GitHub reports (`login`); the
        # mention it was read from is lowercased for the lookup.
        login = data.get("login") if isinstance(data.get("login"), str) else handle
        iri = github_org_iri(login) or github_org_iri(handle) or f"https://github.com/{handle}"
        name = data.get("name") or data.get("login") or handle
        result = (iri, str(name))
    cache[handle] = result
    return result


def _build_github_org_stub(handle_iri: str, name: str, source: str) -> dict[str, Any]:
    """A github-org `org:Organization` stub (idSource = github handle). The
    web-domain cascade in `ownership_check` later anchors it to a ROR id."""
    return {
        "id": github_account_iri(handle_iri) or handle_iri,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {
            "pulse:githubOrganizationHandle": handle_iri,
            "pulse:ror": None,
            "uuid": generate_uuid(),
        },
        "idSource": "pulse:githubOrganizationHandle",
        "schema:name": name,
        "pulse:githubOrganizationHandle": handle_iri,
        "_source": source,
    }


def _org_github_handle_key(org: dict[str, Any]) -> str | None:
    """The organization's GitHub handle IRI, casefolded, if it has one."""
    identifiers = org.get("identifiers")
    for value in (
        org.get("pulse:githubOrganizationHandle"),
        identifiers.get("pulse:githubOrganizationHandle") if isinstance(identifiers, dict) else None,
        org.get("id"),
    ):
        iri = github_org_iri(value) if isinstance(value, str) else None
        if iri:
            return iri.casefold()
    return None


def _anchor_github_handle(
    reconciled: ReconciledEntities, handle: str, iri: str, name: str,
) -> tuple[str, bool, int]:
    """Make the GitHub organization `handle` one entity and return its id.

    Reuses the organization already carrying the handle (a repository owner
    resolved to ROR keeps its ROR id), else adds a github-org stub. Placeholder
    organizations the agents minted for the bare "@handle" string (no
    identifier, so strict validation would exclude them) are folded into it,
    their Memberships moved along. Returns ``(org_id, created, folded)``.
    """
    organizations = reconciled.entities.setdefault("organizations", [])
    key = iri.casefold()
    holder = next(
        (o for o in organizations if isinstance(o, dict) and _org_github_handle_key(o) == key),
        None,
    )
    created = holder is None
    if holder is None:
        holder = _build_github_org_stub(iri, name, STAGE_SOURCE_TAG)
        organizations.append(holder)
    handle_key = _affiliation_text_key(handle)
    placeholders = [
        o for o in organizations
        if isinstance(o, dict) and o is not holder and not organization_is_anchored(o)
        and any(
            _affiliation_text_key(o.get(field)) == handle_key
            for field in ("schema:name", "_original_name")
        )
    ]
    if not placeholders:
        return holder["id"], created, 0
    aliases = holder.setdefault("_aliases", [])
    rewrites: dict[str, str] = {}
    for placeholder in placeholders:
        organizations.remove(placeholder)
        if isinstance(placeholder.get("id"), str):
            rewrites[placeholder["id"]] = holder["id"]
        label = placeholder.get("schema:name")
        if isinstance(aliases, list) and isinstance(label, str) and label not in aliases:
            aliases.append(label)
    repoint_memberships(reconciled, rewrites, source=STAGE_SOURCE_TAG)
    return holder["id"], created, len(placeholders)


def _company_evidence(person: dict[str, Any], resolution: str) -> list[dict[str, Any]]:
    """`_evidence` for a Membership read off the person's GitHub `company`."""
    company = person_company_text(person)
    if company is None:
        return []
    return [{**self_declared_membership_evidence(person, company), "resolution": resolution}]


_COUNTRY_SUFFIX_RE = re.compile(r"\s*\([^)]+\)\s*$")
_HANDLE_RE = re.compile(r"^@\s*")
_TRAILING_PUNCT_RE = re.compile(r"[,.;:\-]+\s*$")
_WS_RE = re.compile(r"\s+")
_ROR_IRI_RE = re.compile(r"https://ror\.org/[0-9a-z]{9}")


class CompanyAffiliationResult(InternalModel):
    """Summary of one stage run, returned for logging / observability."""

    persons_examined: int
    persons_resolved: int
    memberships_created: int
    organizations_created: int
    queries_attempted: int
    queries_accepted: int
    rejection_reasons: dict[str, int]
    placeholders_folded: int = 0


def _clean_query(raw: str) -> str:
    """Strip ``@`` prefix, trailing punctuation, collapse whitespace."""
    s = _HANDLE_RE.sub("", raw).strip()
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    return _WS_RE.sub(" ", s)


def _split_joint(raw: str) -> list[str]:
    """Split joint affiliations (``X / Y``, ``A; B``, or
    ``NTU, UC Berkeley, @google`` when at least one chunk is an
    @-handle — for ``Google, Inc.`` the comma is a suffix delimiter
    and we keep it as one)."""
    parts = re.split(r"\s*[/;]\s*", raw)
    out: list[str] = []
    for part in parts:
        sub = [s.strip() for s in part.split(",") if s.strip()]
        if len(sub) > 1 and any(s.startswith("@") for s in sub):
            out.extend(sub)
        else:
            out.append(part.strip())
    return [s for s in out if s]


def _strip_country(name: str) -> str:
    return _COUNTRY_SUFFIX_RE.sub("", name or "").strip()


def _snippet_values(hit: dict[str, Any], label: str, separator: str = ";") -> list[str]:
    """Read one labelled line (``Aliases: A; B``) of a ROR hit's snippet, the
    only place the search result carries aliases, acronyms and location."""
    prefix = f"{label}:"
    return [
        value.strip()
        for line in str(hit.get("snippet") or "").splitlines()
        if line.startswith(prefix)
        for value in line[len(prefix):].split(separator)
        if value.strip()
    ]


def _name_confirmed(hit: dict[str, Any], query: str, *, acronyms: bool = True) -> bool:
    """Whether the record's own name, alias or acronym appears in the query."""
    return organization_name_matches(
        {
            "name": hit.get("name"),
            "aliases": _snippet_values(hit, "Aliases"),
            "acronyms": _snippet_values(hit, "Acronyms") if acronyms else [],
        },
        query,
    )


def _is_its_country(hit: dict[str, Any], query: str) -> bool:
    """Whether the text is only the name of the country the record is in."""
    location = _snippet_values(hit, "Location", ",")
    return bool(location) and location[-1].casefold() == query.casefold().strip()


def _accept(  # noqa: PLR0911 - one return per condition of the gate
    hits: list[dict[str, Any]], query: str, *, is_handle: bool = False,
) -> tuple[dict | None, str]:
    """Return (winner_or_None, reason). See module docstring."""
    if not hits:
        return None, "no hits"
    top = hits[0]
    score = float(top.get("score", 0.0))
    minimum = UNCONFIRMED_MIN_SCORE if is_handle and score >= MIN_SCORE else MIN_SCORE
    if score < minimum:
        return None, f"top score {score:.2f} < {minimum}"
    exact = _strip_country(top.get("name", "")).casefold() == query.casefold().strip()
    if not exact and not _name_confirmed(top, query):
        return None, f"top hit {top.get('name')!r} is not named in the text"
    if not exact and _is_its_country(top, query):
        return None, f"{query!r} is the country of {top.get('name')!r}, not its name"
    types = {(t or "").lower() for t in (top.get("types") or [])}
    if not (types & ACCEPTED_TYPES):
        return None, f"top types {sorted(types)!r} not a research org"
    conflict = organization_kind_conflict(
        {"name": top.get("name"), "aliases": _snippet_values(top, "Aliases"), "types": sorted(types)},
        query,
    )
    if conflict:
        return None, conflict
    gap = score - float(hits[1].get("score", 0.0)) if len(hits) >= 2 else 1.0
    stripped = _strip_country(top.get("name", "")).lower()
    if gap >= MIN_GAP:
        return top, f"score {score:.2f} gap {gap:.2f}"
    if stripped == query.lower().strip():
        return top, f"score {score:.2f} gap {gap:.2f} exact-name override"
    return None, f"gap {gap:.2f} < {MIN_GAP} and no exact-name match"


def _shared_acronym_hits(hits: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Return every hit carrying the acronym that made the top hit match.

    Empty when the query does not rest on an acronym: the top hit has none in
    the query, or the query also spells out its full name or an alias."""
    if not hits or _name_confirmed(hits[0], query, acronyms=False):
        return []
    words = {word.casefold() for word in re.findall(r"[^\W_]+", query)}

    def used(hit: dict[str, Any]) -> set[str]:
        return {a.casefold() for a in _snippet_values(hit, "Acronyms")} & words

    top_used = used(hits[0])
    return [hit for hit in hits if used(hit) & top_used] if top_used else []


def _at_location(hit: dict[str, Any], location: str) -> bool:
    return any(
        re.search(rf"\b{re.escape(part)}\b", location, re.IGNORECASE)
        for part in _snippet_values(hit, "Location", ",")
    )


def _clear_lead(shared: list[dict[str, Any]]) -> bool:
    """Whether the first holder of an acronym outscores every other one."""
    score = float(shared[0].get("score", 0.0))
    return all(
        score - float(other.get("score", 0.0)) >= SHARED_ACRONYM_LEAD for other in shared[1:]
    )


def _select(
    hits: list[dict[str, Any]],
    query: str,
    *,
    is_handle: bool,
    location: str | None,
    known: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, Any] | None, str]:
    """Settle a shared acronym, then apply the acceptance gate.

    The holder is, in this order: the only one at the person's location; the
    only one already in this repository's graph (``known`` ROR ids); the top
    hit when it clearly outscores the others and the location names none of
    them."""
    shared = _shared_acronym_hits(hits, query)
    if len(shared) <= 1:
        return _accept(hits, query, is_handle=is_handle)
    local = [hit for hit in shared if location and _at_location(hit, location)]
    if len(local) == 1:
        return _accept(local, query, is_handle=is_handle)
    if local:
        return None, "acronym shared by several organizations at the person's location"
    present = [hit for hit in shared if hit.get("ror_id") in known]
    if len(present) == 1:
        return _accept(present, query, is_handle=is_handle)
    if not present and _clear_lead(shared):
        return _accept(shared[:1], query, is_handle=is_handle)
    return None, "acronym shared by several organizations"


class RorSearchCache(InternalModel):
    """Search results of one stage run, keyed by cleaned query.

    The hits are cached rather than the decision, because the same text can
    resolve differently for people in different places."""

    hits: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    accepted: set[str] = Field(default_factory=set)


async def _resolve_one(
    provider: RorRagProvider,
    cache: RorSearchCache,
    raw_company: str,
    *,
    location: str | None = None,
    known: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, Any] | None, str]:
    """Resolve one raw company string. Caches by cleaned query so
    ``Google`` / ``@google`` / ``Google `` share a single search.

    Returns the winning ROR hit dict (with ``ror_id``, ``name``,
    ``types``) so callers can mint a matching Org stub without a
    second round trip. ``None`` when nothing clears the acceptance
    gate. ``location`` is the person's own and ``known`` the ROR ids already
    in the graph, both used for shared acronyms."""
    q = _clean_query(raw_company)
    if not q or q.lower() in NON_ORG_KEYS:
        return None, "non-org key"
    if q not in cache.hits:
        hits = await provider.search(
            query=q, scope_mode="worldwide", top_k=SEARCH_TOP_K, rerank=False,
        )
        norm: list[dict[str, Any]] = []
        for h in hits or []:
            if isinstance(h, dict):
                norm.append(h)
            elif hasattr(h, "model_dump"):
                norm.append(h.model_dump())
            else:
                norm.append(dict(h.__dict__))
        cache.hits[q] = norm
    winner, reason = _select(
        cache.hits[q],
        q,
        is_handle=raw_company.strip().startswith("@"),
        location=location,
        known=known,
    )
    if winner is not None:
        cache.accepted.add(q)
    return winner, reason


# ---------------------------------------------------------------------------
# Membership / Organization materialisation
# ---------------------------------------------------------------------------


def organization_type_from_ror(record: dict[str, Any]) -> str | None:
    """The organization type a ROR record's own ``types`` support, if any."""
    return load_policy("policies.extraction").classify_organization(
        record.get("types"),
    )


def _build_org_stub(hit: dict[str, Any], *, source: str) -> dict[str, Any] | None:
    """Build a minimal Organization entity from a ROR hit. Returns
    ``None`` if the hit lacks a `ror_id` or a name. Schema-conformant to
    ``pulse:OrganizationShape`` (id, type, shacl, identifiers, idSource,
    schema:name).

    The name comes from the ROR record (or a hit carrying it); an IRI is
    never a name, so a hit whose only "name" is a URL builds nothing."""
    ror_id = hit.get("ror_id")
    if not isinstance(ror_id, str) or not ror_id:
        return None
    name = _strip_country(str(hit.get("name") or ""))
    if not name or name.startswith(("http://", "https://")):
        return None
    org = {
        "id": ror_id,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {
            "pulse:ror": ror_id,
        },
        "idSource": "pulse:ror",
        "schema:name": name,
        "pulse:OrganizationType": organization_type_from_ror(hit),
        # Internal provenance — stripped at output by `_drop_internal_keys`
        # unless `?include_internal_fields=true`. Not in the ontology;
        # purely for tooling/debugging.
        "_source": source,
    }
    normalize_organization_identifiers(org)
    # Provider hits must carry the canonical ROR URL. Reject malformed IDs
    # before they can create an organization or a dangling membership.
    if org["identifiers"]["pulse:ror"] != ror_id:
        return None
    return org


def _build_membership(
    *, person_id: str, org_id: str, source: str,
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a Membership entity linking person→org. No role, no dates
    (we have no evidence). Schema-conformant to ``pulse:MembershipShape``.
    ``evidence`` (internal ``_evidence``) records what the link rests on."""
    composite_id = f"{person_id}__{org_id}"
    membership = {
        "id": composite_id,
        "type": "org:Membership",
        "shacl": "pulse:MembershipShape",
        "identifiers": {
            "pulse:composite": composite_id,
            "uuid": generate_uuid(),
        },
        "idSource": "pulse:composite",
        "org:organization": org_id,
        "org:role": None,
        "time:hasBeginning": None,
        "time:hasEnd": None,
        "_source": source,
    }
    if evidence:
        membership["_evidence"] = evidence
    return membership


def _existing_org_ids(reconciled: "ReconciledEntities") -> set[str]:
    out: set[str] = set()
    for org in reconciled.entities.get("organizations") or []:
        if isinstance(org, dict):
            org_id = org.get("id")
            if isinstance(org_id, str):
                out.add(org_id)
    return out


def _existing_membership_keys(reconciled: "ReconciledEntities") -> set[str]:
    out: set[str] = set()
    for m in [*reconciled.memberships, *reconciled.entities.get("memberships", [])]:
        if isinstance(m, dict):
            mid = m.get("id")
            if isinstance(mid, str):
                out.add(mid)
    return out


def _link_membership(
    reconciled: ReconciledEntities, person: dict[str, Any], membership_id: str,
) -> None:
    """Link an accepted Membership and include it in strict validation.

    Reconciliation populates the separate ``memberships`` collection, while
    late producers also populate the entity bucket. Reuse the reconciled body
    when present so its UUID, dates, role and source evidence survive assembly.
    """
    bucket = reconciled.entities.setdefault("memberships", [])
    membership = next(
        m for m in [*reconciled.memberships, *bucket] if m.get("id") == membership_id
    )
    for collection in (reconciled.memberships, bucket):
        matches = [i for i, m in enumerate(collection) if m.get("id") == membership_id]
        if matches:
            for index in matches:
                collection[index] = membership
        else:
            collection.append(membership)
    refs = person.get("org:hasMembership")
    if not isinstance(refs, list):
        refs = [refs] if refs else []
        person["org:hasMembership"] = refs
    if not any(
        (ref.get("@id") if isinstance(ref, dict) else ref) == membership_id
        for ref in refs
    ):
        refs.append(membership_id)


def _materialise(
    *,
    reconciled: "ReconciledEntities",
    person_id: str,
    hits: list[dict[str, Any]],
    source: str,
    existing_org_ids: set[str],
    existing_membership_keys: set[str],
    evidence: list[dict[str, Any]] | None = None,
) -> tuple[int, int]:
    """Push Org stubs + Memberships for each accepted ROR hit. Returns
    ``(memberships_added, organizations_added)``. Mutates ``reconciled``
    in place; updates the existing-id sets so within a single stage
    invocation later persons don't re-add the same org."""
    person = next(
        (
            p for p in reconciled.entities.get("persons", [])
            if isinstance(p, dict) and _person_canonical_id(p) == person_id
        ),
        None,
    )
    if person is None:
        return 0, 0
    orgs = reconciled.entities.setdefault("organizations", [])
    memberships = reconciled.entities.setdefault("memberships", [])
    m_added = 0
    o_added = 0
    for hit in hits:
        ror_id = hit.get("ror_id")
        if not isinstance(ror_id, str) or not _ROR_IRI_RE.fullmatch(ror_id):
            continue
        if ror_id not in existing_org_ids:
            # Only a new organization needs a stub, and a stub needs a name.
            stub = _build_org_stub(hit, source=source)
            if stub is None:
                continue
            orgs.append(stub)
            existing_org_ids.add(ror_id)
            o_added += 1
        composite = f"{person_id}__{ror_id}"
        if composite not in existing_membership_keys:
            memberships.append(
                _build_membership(
                    person_id=person_id, org_id=ror_id, source=source, evidence=evidence,
                ),
            )
            existing_membership_keys.add(composite)
            m_added += 1
        _link_membership(reconciled, person, composite)
    return m_added, o_added


def _person_canonical_id(person: dict[str, Any]) -> str | None:
    """The membership composite needs a stable person id. Prefer the
    pipeline's `id` field, fall back to `@id`."""
    for key in ("id", "@id"):
        value = person.get(key)
        if isinstance(value, str) and value:
            return value
    return None


async def run_resolve_company_to_ror_stage(
    *,
    reconciled: "ReconciledEntities",
    provider: RorRagProvider | None = None,
    github_provider: Any = None,
) -> CompanyAffiliationResult:
    """Stage entry. Materialises one Membership + (when new) one
    Organization per accepted ROR hit, idempotently.

    When ``github_provider`` is supplied, `@handle` mentions in the person's
    ``_company`` / ``_bio`` that GitHub confirms are *organizations* are linked
    as github-org affiliations (and excluded from the free-text ROR search,
    which is far less reliable for a handle); the github org then resolves to
    ROR via the web-domain cascade in ``ownership_check``.

    Re-running the stage on a graph that already contains its earlier
    output is a no-op — both the org set and the membership composite
    set are pre-computed from `reconciled.entities` so duplicates can't
    creep in across re-runs.
    """
    provider = provider or build_default_provider()
    if provider is None:
        logger.warning(
            "resolve_company_to_ror: RorRagProvider unavailable (check "
            "V2_ROR_RAG_ENABLED + SOURCES_API_URL); stage skipped",
        )
        return CompanyAffiliationResult(persons_examined=0, persons_resolved=0, memberships_created=0, organizations_created=0, queries_attempted=0, queries_accepted=0, rejection_reasons={"provider_unavailable": 1})

    persons = reconciled.entities.get("persons") or []
    cache = RorSearchCache()
    gh_cache: dict[str, tuple[str, str] | None] = {}
    reasons: dict[str, int] = {}
    resolved_persons: set[str] = set()
    memberships_added = 0
    organizations_added = 0

    existing_org_ids = _existing_org_ids(reconciled)
    existing_membership_keys = _existing_membership_keys(reconciled)
    placeholders_folded = 0

    for person in persons:
        if not isinstance(person, dict):
            continue
        person_id = _person_canonical_id(person)
        if not person_id:
            continue

        # --- GitHub @handle -> org affiliation (from _company + _bio) -------
        # A handle GitHub confirms is an organization is linked directly; record
        # it so the free-text ROR search below skips that chunk (an @handle is a
        # much weaker free-text ROR query than a confirmed github org).
        github_handles: set[str] = set()
        if github_provider is not None:
            for handle in _extract_at_handles(person):
                meta = await asyncio.to_thread(
                    _github_org_iri_and_name,
                    github_provider,
                    handle,
                    gh_cache,
                )
                if meta is None:
                    continue
                iri, name = meta
                github_handles.add(handle)
                org_id, created, folded = _anchor_github_handle(reconciled, handle, iri, name)
                if created:
                    organizations_added += 1
                existing_org_ids.add(org_id)
                if folded:
                    placeholders_folded += folded
                    # Folding renamed Memberships; refresh the composite set.
                    existing_membership_keys = _existing_membership_keys(reconciled)
                composite = f"{person_id}__{org_id}"
                if composite not in existing_membership_keys:
                    in_company = handle in {
                        h.lower() for h in find_at_handles(person_company_text(person))
                    }
                    reconciled.entities.setdefault("memberships", []).append(
                        _build_membership(
                            person_id=person_id, org_id=org_id, source=STAGE_SOURCE_TAG,
                            evidence=(
                                _company_evidence(person, f"github_organization:{iri}")
                                if in_company
                                else [{"source": "github_profile_bio", "retrieval": "github.get_user",
                                       "handle": f"@{handle}", "resolution": f"github_organization:{iri}"}]
                            ),
                        ),
                    )
                    existing_membership_keys.add(composite)
                    memberships_added += 1
                    resolved_persons.add(person_id)
                _link_membership(reconciled, person, composite)

        raw_companies = _read_company(person)
        if not raw_companies:
            continue
        if isinstance(raw_companies, str):
            raw_list = [raw_companies]
        elif isinstance(raw_companies, list):
            raw_list = [c for c in raw_companies if isinstance(c, str)]
        else:
            continue

        candidate_hits: list[dict[str, Any]] = []
        for raw in raw_list:
            for part in _split_joint(raw):
                # Skip a chunk already linked as a github org above.
                if part.startswith("@") and _clean_query(part).lower() in github_handles:
                    continue
                hit, reason = await _resolve_one(
                    provider, cache, part,
                    location=_read_location(person), known=existing_org_ids,
                )
                if hit is not None:
                    ror_id = hit.get("ror_id")
                    if isinstance(ror_id, str) and ror_id and not any(
                        h.get("ror_id") == ror_id for h in candidate_hits
                    ):
                        candidate_hits.append(hit)
                else:
                    reasons[reason] = reasons.get(reason, 0) + 1

        if not candidate_hits:
            continue

        m_added, o_added = _materialise(
            reconciled=reconciled,
            person_id=person_id,
            hits=candidate_hits,
            source=STAGE_SOURCE_TAG,
            existing_org_ids=existing_org_ids,
            existing_membership_keys=existing_membership_keys,
            evidence=_company_evidence(person, "ror_search"),
        )
        if m_added > 0:
            resolved_persons.add(person_id)
            memberships_added += m_added
            organizations_added += o_added

    result = CompanyAffiliationResult(
        persons_examined=len(persons),
        persons_resolved=len(resolved_persons),
        memberships_created=memberships_added,
        organizations_created=organizations_added,
        queries_attempted=len(cache.hits),
        queries_accepted=len(cache.accepted),
        rejection_reasons=reasons,
        placeholders_folded=placeholders_folded,
    )
    logger.info(
        "resolve_company_to_ror: persons_examined=%d persons_resolved=%d "
        "memberships_created=%d organizations_created=%d "
        "queries=%d accepted=%d",
        result.persons_examined,
        result.persons_resolved,
        result.memberships_created,
        result.organizations_created,
        result.queries_attempted,
        result.queries_accepted,
    )
    return result


# Synchronous facade for call sites that do not have an event loop
# (e.g. the unit-tests of older stages). The async version above is
# preferred — the orchestrator runs inside the FastAPI event loop.
def run_resolve_company_to_ror_stage_sync(
    *,
    reconciled: "ReconciledEntities",
    provider: RorRagProvider | None = None,
) -> CompanyAffiliationResult:
    return asyncio.run(
        run_resolve_company_to_ror_stage(reconciled=reconciled, provider=provider),
    )
