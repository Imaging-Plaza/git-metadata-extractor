"""Project the extracted entities into the v3 **raw** (substrate) shapes.

The middle layer the pipeline was skipping. `canonical_projection` translated
the flat v2 form straight into the closed canonical shapes, which meant
everything the canonical layer has no slot for was simply dropped — follower
counts, biographies, locations, avatars, branch counts, release counts, ~20
repository fields the providers already fetch.

None of that was ever missing from the ontology. `RawPlatformProfileShape`
declares `pulse:followerCount`, `pulse:biography`, `pulse:location`,
`pulse:company`, `schema:image`, `schema:url`; `RawRepositoryShape` declares
`pulse:archived`, `pulse:defaultBranch`, `pulse:openIssueCount`,
`pulse:releaseCount`, `pulse:visibility` and forty more. The raw layer is
deliberately **open** at the entity level (`sh:closed false`) precisely so it
can hold what a source actually said, before the unifier decides what is
canonical.

**Provenance anchoring comes from the shapes, not from a convention we
invented.** `pulse:partOfRun` points at a `pulse:ExtractionOutput`, and
`ExtractionOutputShape` carries `prov:wasGeneratedBy` → `pulse:ExtractionRun`
plus `pulse:platform`. So the unit of substrate is *one platform's slice of one
run*, and that is what a named graph should be named after — which answers the
architecture document's open gap 3.

Note which raw shapes are closed: the entity shapes for Person and
Organization are open, but `RawRepositoryShape`, `RawArticleShape` and both
profile shapes are **closed**. So the packaged raw mappings may only name
properties those shapes declare;
`tests/v2/test_raw_projection.py::test_every_mapping_target_is_declared_by_its_shape`
checks that against the real TTL rather than trusting this docstring.
"""

from __future__ import annotations

import logging
from functools import partial
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from git_metadata_extractor.mapping import load_policy, map_fields
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    PERSON_PROFILE_KEYS,
    _as_list,
    _host_and_path,
    _is_empty,
    _platform_for,
    article_companions,
    bare_doi,
    bare_handle,
    bare_orcid,
    deposit_iri,
    organization_ror,
    profile_iri,
    profile_urls,
)
from git_metadata_extractor.pipeline.stages.retrieval_status import SKIPPED
from git_metadata_extractor.pipeline.stages.snapshot_lineage import (
    observed_snapshot_lineage,
    snapshot_lineage,
)
from git_metadata_extractor.pipeline.stages.source_attribution import split_by_source
from git_metadata_extractor.providers.sources_service import (
    current_source_snapshots,
    current_sources_version,
    snapshot_sourced,
)
from git_metadata_extractor.validation.metadata import strip_internal_metadata

_ONTOLOGY_POLICY = load_policy("policies.ontology")

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

logger = logging.getLogger(__name__)


def extraction_output_iri(run_id: str, platform: str) -> str:
    """One platform's slice of one run — the substrate's unit of grouping.

    This is the IRI a named graph should carry: `pulse:ExtractionOutput` is what
    `pulse:partOfRun` points at, and it links onward to the `ExtractionRun` via
    `prov:wasGeneratedBy`.
    """
    slug = platform.removeprefix("pulse:").lower()
    return f"urn:pulse:output:{run_id}:{slug}"


def extraction_output(
    *,
    run_id: str,
    platform: str,
    run_iri: str,
    generated_at: str | None = None,
    snapshot_iri: str | None = None,
) -> dict[str, Any]:
    node: dict[str, Any] = {
        "@id": extraction_output_iri(run_id, platform),
        "@type": "pulse:ExtractionOutput",
        "pulse:platform": platform,
        "prov:wasGeneratedBy": {"@id": run_iri},
    }
    if generated_at:
        node["prov:generatedAtTime"] = generated_at
    if snapshot_iri:
        node["prov:used"] = {"@id": snapshot_iri}
    return node


#: Platforms whose substrate content this service reads out of an
#: remote sources index. Snapshot metadata comes from the service consulted
#: during this extraction, never a locally installed library distribution.
#:
#: **GitHub is deliberately absent.** Its entity data comes from the live REST
#: API on every current path, so stamping it with the library version would
#: claim a reproducibility the data does not have — the repository that answered
#: yesterday can answer differently today and no version records that. A source
#: with no version gets no snapshot at all rather than a snapshot asserting
#: only what `pulse:platform` already says.
_INDEX_BACKED = frozenset(_ONTOLOGY_POLICY.index_backed_platforms)


def index_version() -> str | None:
    """Observed remote service build for this run; absent means no snapshot."""
    return current_sources_version()


def source_snapshot_iri(platform: str, version: str) -> str:
    """One source, as of one index build.

    The version is in the IRI because that is what makes the node shared: two
    runs a month apart against the same build name the same snapshot, which is
    the distinction between "what the source was" and "what a run made of it".
    """
    return f"urn:pulse:snapshot:{platform.removeprefix('pulse:').lower()}:{version}"


def source_snapshot(platform: str) -> dict[str, Any] | None:
    """The `pulse:SourceSnapshot` an output `prov:used`, when there is one."""
    slug = platform.removeprefix("pulse:").lower()
    if snapshot_sourced(slug):
        candidates = [item for item in current_source_snapshots() if item.source == slug]
        snapshot = candidates[0] if len(candidates) == 1 else None
        if platform not in _INDEX_BACKED or snapshot is None:
            return None
        if snapshot.catalog_id or snapshot.upstream:
            return {**snapshot_lineage(snapshot)[0], "pulse:platform": platform}
        identity = sha256(snapshot.model_dump_json().encode()).hexdigest()
        return {
            "@id": source_snapshot_iri(platform, identity),
            "@type": "pulse:SourceSnapshot",
            "schema:name": snapshot.id,
            "schema:softwareVersion": snapshot.version,
            "pulse:platform": platform,
        }
    version = index_version()
    if platform not in _INDEX_BACKED or not version:
        return None
    return {
        "@id": source_snapshot_iri(platform, version),
        "@type": "pulse:SourceSnapshot",
        "schema:name": platform.removeprefix("pulse:").lower(),
        "schema:softwareVersion": version,
        "pulse:platform": platform,
    }


#: Properties whose value is an IRI reference rather than a literal, so they
#: serialise as `{"@id": ...}`. Taken from the shapes' `sh:nodeKind sh:IRI`.
_IRI_VALUED = frozenset(_ONTOLOGY_POLICY.iri_properties)


def _coerce(prop: str, value: Any) -> Any:
    if prop in _IRI_VALUED:
        return {"@id": value} if isinstance(value, str) else None
    return value


# --------------------------------------------------------------------------
# entity projections
# --------------------------------------------------------------------------

#: Carried straight through from the flat form, per type. The raw *entity*
#: shapes for Person and Organization are open, so an unmapped property is
#: tolerated there — but passing junk through would defeat the point of having
#: shapes, so these lists stay explicit.
_PASSTHROUGH = _ONTOLOGY_POLICY.raw_passthrough


def _base(node: Mapping[str, Any], node_type: str) -> dict[str, Any]:
    out: dict[str, Any] = {"@id": node["@id"], "@type": node_type}
    for key in _PASSTHROUGH.get(node_type, ()):
        if key in node and not _is_empty(node[key]):
            out[key] = node[key]
    return out


def _raw_profile(
    *,
    handle_value: Any,
    subject_iri: str,
    node: Mapping[str, Any],
    organization: bool,
) -> dict[str, Any] | None:
    """A `Raw*ProfileShape` node carrying everything the platform told us.

    A person's profile also takes the person's `schema:url` values on its own
    host, through the same rule the canonical projection applies
    (`profile_urls`). Without it the store-side canonical graph, which is built
    from this layer, could not reproduce the profile URL `/v2/extract` returns.
    """
    platform, instance, handle = _platform_for(handle_value)
    if platform is None or not handle:
        return None

    kind = "org-profile" if organization else "profile"
    profile: dict[str, Any] = map_fields(
        "raw.profile_base",
        {
            "id": profile_iri(platform, handle, instance=instance, kind=kind),
            "type": "pulse:OrganizationProfile"
            if organization
            else "pulse:PlatformProfile",
            "platform": platform,
        },
    )
    if organization:
        profile["pulse:organizationHandle"] = handle
        profile["pulse:organizationProfileOf"] = {"@id": subject_iri}
        if platform == "pulse:GitHub":
            profile.update(map_fields("raw.organization_profile", node))
    else:
        profile["pulse:platformUsername"] = [handle]
        profile["pulse:profileOf"] = {"@id": subject_iri}
        if platform == "pulse:GitHub":
            profile.update(map_fields("raw.person_profile", node))
        email = node.get("schema:email")
        if not _is_empty(email):
            profile["schema:email"] = email if isinstance(email, list) else [email]
        own_host = profile_urls(_as_list(node.get("schema:url")), handle_value)
        if own_host:
            # Beside, not instead of, the account's own homepage (`_blog`).
            merged: dict[str, Any] = {}
            for ref in [*_as_list(profile.get("schema:url")), *own_host]:
                merged.setdefault(
                    str(ref.get("@id") if isinstance(ref, dict) else ref),
                    ref,
                )
            profile["schema:url"] = list(merged.values())

    if instance:
        profile["pulse:platformInstance"] = {"@id": instance}
    return profile


def _deposit(node: Mapping[str, Any], article_iri: str) -> dict[str, Any] | None:
    """The platform record an article was found in.

    Mirrors `canonical_projection._deposit` deliberately, including refusing to
    emit one without both `pulse:platform` and `schema:datePublished`: the
    canonical `DepositShape` requires both, so a partial deposit in the
    substrate would be a node that can never be promoted.
    """
    platform, instance, internal_id = _platform_for(
        node.get("pulse:infoscienceArticleIdentifier"),
    )
    published = node.get("schema:datePublished")
    if platform is None or not internal_id or _is_empty(published):
        return None

    deposit: dict[str, Any] = map_fields(
        "raw.deposit",
        {
            "id": deposit_iri(platform, internal_id),
            "platform": platform,
            "platformInternalId": internal_id,
            "datePublished": published,
            "depositOf": {"@id": article_iri},
        },
    )
    if instance:
        deposit["pulse:platformInstance"] = {"@id": instance}
    return deposit


def _project_person(node: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict]]:
    out = _base(node, "schema:Person")
    profiles: list[dict[str, Any]] = []
    for key in PERSON_PROFILE_KEYS:
        profile = _raw_profile(
            handle_value=node.get(key),
            subject_iri=out["@id"],
            node=node,
            organization=False,
        )
        if profile is not None:
            profiles.append(profile)

    orcid = bare_orcid(node.get("pulse:orcidIdentifier"))
    if orcid:
        out["pulse:orcidIdentifier"] = [orcid]
    if profiles:
        out["pulse:hasProfile"] = [{"@id": p["@id"]} for p in profiles]
    return out, profiles


def _project_organization(node: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict]]:
    out = _base(node, "org:Organization")

    # Re-derive `pulse:ror` from the id when the id *is* a ROR.
    #
    # `build_jsonld_output` strips the field in that case — the `@id` already
    # carries it and the v2 Organization shape is closed against it — so the
    # flat form the substrate projects from has no `pulse:ror` at all. The
    # canonical projection re-derives it (§3f, the 50% -> 85% fix); the raw
    # projection did not, and the consequences only showed up when the unifier
    # read the substrate: 40 of 102 organizations failed `OrganizationShape`'s
    # identity `sh:or`, and the ROR match key — the *primary* one for
    # organizations — never fired once, because the field was not there.
    ror = organization_ror(node)
    if ror and _is_empty(out.get("pulse:ror")):
        out["pulse:ror"] = ror
    out.update(map_fields("raw.organization", node))

    profiles: list[dict[str, Any]] = []
    for key in (
        "pulse:githubOrganizationHandle",
        "pulse:infoscienceOrganizationIdentifier",
    ):
        profile = _raw_profile(
            handle_value=node.get(key),
            subject_iri=out["@id"],
            node=node,
            organization=True,
        )
        if profile is not None:
            profiles.append(profile)
    if not profiles:
        profile = _raw_profile(
            handle_value=out["@id"],
            subject_iri=out["@id"],
            node=node,
            organization=True,
        )
        if profile is not None:
            profiles.append(profile)
    if profiles:
        out["pulse:hasOrganizationProfile"] = [{"@id": p["@id"]} for p in profiles]
    return out, profiles


def _project_repository(node: Mapping[str, Any]) -> dict[str, Any]:
    out = _base(node, "schema:SoftwareSourceCode")
    raw_handle = node.get("pulse:githubRepositoryHandle")
    handle = bare_handle(raw_handle)
    if handle:
        out["pulse:repositoryHandle"] = handle
    platform, _instance, _first = _platform_for(raw_handle)
    if platform is None:
        platform, _instance, _first = _platform_for(out["@id"])
    if platform:
        out["pulse:platform"] = platform

    out.update(map_fields("raw.repository", node))

    return out


def _project_contribution(node: Mapping[str, Any]) -> dict[str, Any]:
    """One platform's report of a person's commits on a repository.

    Carries no `pulse:partOfRun`: `RawContributionShape` declares none, for the
    same reason `RawMembershipShape` does not — the anchor belongs to entities
    a source describes, not to the edges between them. The named graph it is
    written into is its attribution, which is why
    `substrate._NAMES_SUBJECT` has to route it.
    """
    return _base(node, "pulse:Contribution")


#: Marks a deposit a citation document described (`_project_article`). Internal,
#: so the raw graph never carries it.
_DESCRIBED_BY_DOCUMENT = "_described_by_document"


def _cited_by_document(source: Mapping[str, Any]) -> bool:
    """Whether a GitHub repository's citation document is what described this article."""
    citation_source = source.get("_citation_source")
    if not isinstance(citation_source, dict) or not citation_source.get("document"):
        return False
    platform, _instance, _first = _platform_for(citation_source.get("repository"))
    return platform == "pulse:GitHub"


def _project_article(node: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict]]:
    """An article plus the platform record it was found in.

    The deposit is minted **here** and not only in the canonical projection,
    which is where it was until unification tried to build canonical from the
    substrate and found 26 of 26 articles missing a required
    `pulse:hasDeposit`. The substrate is the durable layer: anything the
    canonical layer needs and the substrate does not hold is unrecoverable
    from the store, however conformant the raw graph looks.

    `RawArticleShape` declares `pulse:hasDeposit`, so this was always the
    intended home; it just had no consumer. Note that raw conformance stayed at
    119/119 without it — `RawArticleShape` has no `sh:minCount` on the property
    — which is why measuring the raw layer against the *raw* shapes never
    caught it. Well-formed and sufficient are different questions.
    """
    out = _base(node, "schema:ScholarlyArticle")
    doi = bare_doi(node.get("schema:identifier") or node.get("pulse:doi"))
    if doi:
        out["pulse:doi"] = [doi]
    keywords = node.get("_keywords")
    if not _is_empty(keywords):
        out["pulse:keyword"] = keywords

    # The deposit read from the article's own fields, and any the article
    # describes inline (its OpenAlex record), plus its yearly citation counts.
    # Each deposit reference sits in the slice of its own platform, except one
    # a citation document named: the document, not that platform, said it.
    first = _deposit(node, out["@id"])
    if first is not None and _cited_by_document(node):
        first[_DESCRIBED_BY_DOCUMENT] = True
    deposits, yearly = article_companions(
        node,
        out["@id"],
        deposit_mapping="raw.deposit",
        first_deposit=first,
    )
    if deposits:
        out["pulse:hasDeposit"] = [{"@id": d["@id"]} for d in deposits]
    if yearly:
        out["pulse:hasYearlyCitationCount"] = [{"@id": y["@id"]} for y in yearly]
    return out, [*deposits, *yearly]


_PAIR = {
    "schema:Person": _project_person,
    "org:Organization": _project_organization,
    # Articles mint a companion node too, since the deposit moved here.
    "schema:ScholarlyArticle": _project_article,
}
_SINGLE = {
    "schema:SoftwareSourceCode": _project_repository,
    "org:Membership": lambda n: _base(n, "org:Membership"),
    "pulse:Contribution": _project_contribution,
}

#: Types the substrate deliberately does not carry. Empty, and worth knowing
#: why it exists at all.
#:
#: `pulse:Contribution` was here, on the reasoning that a contribution is a
#: *derived* edge because "we compute commit counts". **That was wrong about
#: the count**: `agents/rule_based/contribution_agent.py` reads GitHub's
#: `contributions` field, so the number is something a platform *reports*, and
#: it belongs in the layer that records what sources said. Two further facts
#: settled it (2026-09-09):
#:
#: - `RawPersonShape` already declares `pulse:hasContribution` with
#:   `sh:class pulse:Contribution`, so the raw layer expects these nodes to
#:   exist — while no raw shape targeted the class, making it the one entity
#:   type the raw layer referenced and could not validate.
#: - The canonical `ContributionShape` requires `pulse:contributionCount`
#:   (`sh:minCount 1`), so the unifier cannot assert an edge without one. With
#:   the count absent from the substrate there was nothing to assert, and the
#:   store-side canonical graph had **no contributions at all** while
#:   `/v2/extract` returned 46.
#:
#: Ontology patch 06 (upstreamed; see ontology/patches/README.md) added the
#: missing shape.
#: What remains derived is the *aggregate* across platforms and runs, which is
#: the canonical node's business and is where the provenance record goes.
#:
#: Kept as an (empty) set rather than deleted: the distinction it encodes is
#: real and the next derived type — something the unifier computes rather than
#: reads — belongs here.
_DERIVED_TYPES: frozenset[str] = frozenset()


#: Hosts whose ids name a **registry** rather than an account-hosting platform.
#:
#: Deliberately separate from the account-hosting policy: adding
#: `ror.org` there would mint an `OrganizationProfile` for every ROR-identified
#: organization, and a ROR id is an identity, not an account — there is no
#: profile page, no handle, no follower count. What is needed here is only the
#: provenance anchor: which source said this.
#:
#: Without an entry, a ROR-identified organization has no platform, so no
#: `pulse:ExtractionOutput`, so no `pulse:partOfRun` — and it fell through into
#: the graph that describes the extraction, as though the registry's name for
#: it were a fact about the run. `pulse:ROR` came from ontology patch 05
#: (upstreamed; see ontology/patches/README.md); see §2.7 of
#: ONTOLOGY_V3_REQUIREMENTS.md for why the enumeration is the right home.
_REGISTRY_PLATFORM_BY_HOST = _ONTOLOGY_POLICY.registry_platforms

#: Flat-form fields whose **value** is a URL on the source that asserted the
#: entity, for entities that cannot carry a platform themselves.
#:
#: Articles are the only case, and the list is deliberately not "every
#: Infoscience identifier field". `RawArticleShape` is `sh:closed` and declares
#: no `pulse:platform`, and an article's id is its DOI — `doi.org` is a
#: resolver, not the repository that holds the record. So the projected node
#: offers no platform signal at all, and every article landed in the graph
#: reserved for extraction metadata. The Infoscience URL it was found through
#: is the signal, and it exists only on the flat node.
#:
#: The person and organization equivalents were in this table until tracing
#: which signal decided each anchor across the corpus showed they never fire:
#: a person or organization carrying an Infoscience URL gets an Infoscience
#: *profile* from the same value, and the profile is checked first. Only the
#: article field ever reaches here — 26 times per corpus pass, one per article.
_SOURCE_URL_FIELDS = tuple(_ONTOLOGY_POLICY.source_url_fields)


#: Only these raw shapes declare `pulse:partOfRun`. `RawMembershipShape` is
#: closed and does not, so stamping every entity with it makes memberships
#: violate — the anchor belongs to the entities a source describes, not to the
#: edges between them, which are derived.
_PART_OF_RUN_TYPES = frozenset(_ONTOLOGY_POLICY.part_of_run_types)


def _registry_platform(iri: Any) -> str | None:
    """The registry that minted this id, for entities held by no platform."""
    host = _host_and_path(iri)[0]
    return _REGISTRY_PLATFORM_BY_HOST.get(host) if host else None


def _platform_of(  # noqa: PLR0911
    entity: Mapping[str, Any],
    profiles: list[dict[str, Any]],
    source: Mapping[str, Any],
) -> str | None:
    """Which platform slice this entity belongs to.

    Five signals, in descending order of directness: its own profile (that is
    the account the data came from), a `pulse:platform` already on the entity
    (repositories carry one directly), the id read as a platform URL, the id
    read as a registry id, and finally a source URL on the flat node.

    The last two are fallbacks for entities no platform holds an account for,
    not re-attributions: an organization discovered through its GitHub org and
    *then* resolved to a ROR keeps the GitHub anchor, because GitHub is what
    asserted most of the properties the node carries.

    This is the *anchor*, no longer the whole answer. `source_attribution`
    splits the node into one slice per asserting source and leaves on this
    anchor only what it cannot attribute — so the ROR in the example above now
    lands in the ROR slice while the GitHub-described properties stay here.
    """
    if entity.get("@type") == "schema:ScholarlyArticle" and _cited_by_document(source):
        return "pulse:GitHub"
    if profiles:
        from_profile = profiles[0].get("pulse:platform")
        if from_profile:
            return str(from_profile)
    declared = entity.get("pulse:platform")
    if declared:
        return str(declared)
    platform, _instance, _first = _platform_for(entity["@id"])
    if platform:
        return platform
    registry = _registry_platform(entity["@id"])
    # A late-resolved organization may retain its UUID while carrying a ROR
    # identifier. Use that registry only after the existing profile/platform
    # routes, so GitHub-described properties retain their original anchor.
    if not registry and entity.get("@type") == "org:Organization":
        registry = _registry_platform(organization_ror(source))
    if registry:
        return registry
    for field in _SOURCE_URL_FIELDS:
        platform, _instance, _first = _platform_for(source.get(field))
        if platform:
            return platform
    return None


def _document_author_evidence(node: Mapping[str, Any], out: Mapping[str, Any]) -> dict[str, Any] | None:
    evidence = node.get("_document_author")
    if (
        out.get("@type") == "schema:Person" and isinstance(evidence, dict)
        and evidence.get("document") == "DESCRIPTION"
        and _platform_for(evidence.get("repository"))[0] == "pulse:GitHub"
        and isinstance(evidence.get("name"), str)
        and bare_orcid(evidence.get("orcid")) in out.get("pulse:orcidIdentifier", [])
    ):
        return evidence
    return None


def _slices(
    out: Mapping[str, Any],
    profiles: list[dict[str, Any]],
    *,
    anchor: str,
    document_author: Mapping[str, Any] | None = None,
    document_origin: bool = False,
) -> list[tuple[str, dict[str, Any]]]:
    """`split_by_source`, with the empty case folded back onto the anchor.

    An entity carrying nothing but `@id` and `@type` splits into no slices at
    all, because every slice is identity-only and `split_by_source` drops
    those. Emitting nothing would delete the entity from the substrate — and a
    bare node is still a source saying "this exists", which is exactly the kind
    of assertion the raw layer is for.
    """
    split = [
        (platform, node)
        for platform, node in split_by_source(
            out, profiles, anchor=anchor,
            observed_orcid_platform="pulse:GitHub" if document_author else None,
            preserve_orcid_assertion=bool(document_author and not document_origin),
        )
        if platform is not None
    ]
    if document_author:
        for platform, assertion in split:
            if platform == "pulse:GitHub":
                existing = assertion.get("schema:name")
                name = document_author["name"]
                if not existing:
                    assertion["schema:name"] = name
                elif existing != name:
                    names = existing if isinstance(existing, list) else [existing]
                    assertion["schema:name"] = list(dict.fromkeys([*names, name]))
    return split or [(anchor, dict(out))]


def _project_one(
    node: Mapping[str, Any],
    node_type: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """Project one node, or None when the substrate should not carry it."""
    if node_type in _DERIVED_TYPES:
        return None
    if node_type in _PAIR:
        return _PAIR[node_type](node)
    if node_type in _SINGLE:
        return _SINGLE[node_type](node), []
    return None


def _output_for(  # noqa: PLR0913 — one keyword per piece of run context
    platform: str,
    *,
    outputs: dict[str, dict[str, Any]],
    snapshots: dict[str, dict[str, Any]],
    run_id: str,
    run_iri: str,
    generated_at: str | None,
) -> dict[str, Any]:
    """The `pulse:ExtractionOutput` for `platform`, minting it on first use.

    Mints the platform's `pulse:SourceSnapshot` at the same time, because the
    two are decided together: an output points at a snapshot only when the
    source it names has a version, and that is a property of the platform
    rather than of the entity that happened to arrive first.
    """
    existing = outputs.get(platform)
    if existing is not None:
        return existing
    snapshot = source_snapshot(platform)
    if snapshot is not None:
        snapshots[snapshot["@id"]] = snapshot
    output = extraction_output(
        run_id=run_id,
        platform=platform,
        run_iri=run_iri,
        generated_at=generated_at,
        snapshot_iri=snapshot["@id"] if snapshot else None,
    )
    outputs[platform] = output
    return output


def _record_retrieval(
    retrieval: Mapping[str, str] | None,
    outputs: dict[str, dict[str, Any]],
    mint: Callable[[str], dict[str, Any]],
) -> None:
    """Give every platform the run asked an output, and every output a status."""
    if retrieval is None:
        return
    for platform in retrieval:
        mint(platform)
    for platform, output in outputs.items():
        output["pulse:retrievalStatus"] = retrieval.get(platform, SKIPPED)


def project_raw(  # noqa: PLR0913 — one keyword per piece of run context
    nodes: Iterable[Mapping[str, Any]],
    *,
    run_id: str,
    run_nodes: Iterable[Mapping[str, Any]] = (),
    run_iri: str | None = None,
    generated_at: str | None = None,
    retrieval: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Project entities into the raw shapes, grouped by extraction output.

    Every raw entity gets `pulse:partOfRun` → the `pulse:ExtractionOutput` for
    the source that asserted it, and each output links to the run. That chain
    is what lets a canonical triple be traced back to the source that asserted
    it.

    An entity with more than one source is emitted **once per source**, with
    the properties partitioned between the copies by `source_attribution`.
    Same `@id` in several named graphs is the substrate's normal shape — it is
    what two runs over one repository already produce — and `unify.cluster`
    collapses them by IRI without a vote.

    `run_nodes` is the `ExtractionRun` (and its `SoftwareAgent`) as produced by
    `extraction_run.build_extraction_run`, and they are **included in the
    output graph** rather than merely referenced. `ExtractionOutputShape`
    constrains `prov:wasGeneratedBy` with `sh:class pulse:ExtractionRun`, which
    can only resolve if the run node is in the graph being validated — a
    dangling reference is a violation, not a forward declaration. It is also
    what makes a substrate graph self-describing once loaded into the store.

    `retrieval` is `platform -> pulse:retrievalStatus` for this run, from
    `retrieval_status.observed_retrieval_statuses`. When given, every platform
    in it gets an output even if it holds no entity, and every output gets a
    status (`Skipped` for a platform no call reached). That is what tells a
    source that refused apart from one that answered it holds nothing. `None`
    means the run was not observed, and no output claims a status.
    """
    run_nodes = list(run_nodes)
    if run_iri is None:
        run_iri = next(
            (
                str(node["@id"])
                for node in run_nodes
                if str(node.get("@type")) == "pulse:ExtractionRun"
            ),
            f"urn:pulse:run:{run_id}",
        )
    projected: list[dict[str, Any]] = []
    minted: dict[str, dict[str, Any]] = {}
    outputs: dict[str, dict[str, Any]] = {}
    snapshots: dict[str, dict[str, Any]] = {}
    snapshots.update({node["@id"]: node for node in observed_snapshot_lineage()})
    skipped: dict[str, int] = {}

    for node in nodes:
        if not isinstance(node, dict) or not node.get("@id"):
            continue
        node_type = str(node.get("@type") or "")
        projected_pair = _project_one(node, node_type)
        if projected_pair is None:
            key = node_type or "(untyped)"
            skipped[key] = skipped.get(key, 0) + 1
            continue
        out, profiles = projected_pair

        anchor = _platform_of(out, profiles, node)
        document_author = _document_author_evidence(node, out)
        document_origin = node.get("_document_author_origin") is True
        if document_author and document_origin:
            anchor = "pulse:GitHub"
        if anchor is None or node_type not in _PART_OF_RUN_TYPES:
            projected.append(out)
        else:
            # One node per asserting source. `split_by_source` leaves anything
            # it cannot attribute on the anchor slice, so an entity with a
            # single source comes back as the single node it always was.
            # A deposit a citation document described stays with the anchor.
            routed = [p for p in profiles if not p.get(_DESCRIBED_BY_DOCUMENT)]
            for platform, node_slice in _slices(
                out, routed, anchor=anchor, document_author=document_author, document_origin=document_origin,
            ):
                output = _output_for(
                    platform,
                    outputs=outputs,
                    snapshots=snapshots,
                    run_id=run_id,
                    run_iri=run_iri,
                    generated_at=generated_at,
                )
                node_slice["pulse:partOfRun"] = {"@id": output["@id"]}
                projected.append(node_slice)

        for profile in profiles:
            minted[profile["@id"]] = profile

    _record_retrieval(
        retrieval,
        outputs,
        partial(
            _output_for,
            outputs=outputs,
            snapshots=snapshots,
            run_id=run_id,
            run_iri=run_iri,
            generated_at=generated_at,
        ),
    )

    if skipped:
        logger.info("raw_projection: skipped unmapped types %s", skipped)

    return {
        "@graph": strip_internal_metadata([
            *projected,
            *minted.values(),
            *outputs.values(),
            *snapshots.values(),
            *run_nodes,
        ]),
    }


__all__ = [
    "extraction_output",
    "extraction_output_iri",
    "index_version",
    "project_raw",
    "source_snapshot",
    "source_snapshot_iri",
]
