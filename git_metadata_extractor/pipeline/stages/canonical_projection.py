"""Project the v2 output graph into the v3 canonical shapes.

`PROVENANCE_ARCHITECTURE.md` phase 2's larger half: the platform-profile
identity model. Today a Person carries a flat `pulse:githubUsername`; v3 wants
`pulse:hasProfile` → a `pulse:PlatformProfile` node, because the store-side
unifier (phase 4) links *profiles* to canonical Persons and cannot do that
against a flat string.

**Gated off by default** (`V2_CANONICAL_OUTPUT_ENABLED`). This runs alongside
the v2 output rather than replacing it, for one reason: the v3 canonical shapes
are `sh:closed`, so the projection is either right or produces a graph that
validates as neither v2 nor v3. Building it beside the real output lets the
projection be validated against the actual v3 SHACL — see
`scripts/v2/canonical_conformance.py` — and the flip becomes a default change
plus a re-baseline once the conformance number is understood.

**What this drops, and why that is a gap in *this module*, not the ontology:**

1. Follower counts, biographies, locations, avatars and homepages have no slot
   on the closed canonical shapes — but `RawPlatformProfileShape` declares
   `pulse:followerCount`, `pulse:biography`, `pulse:location`,
   `pulse:company`, `pulse:socialLink`, `schema:image` and `schema:url`. They
   belong to the **raw** layer. This module projects flat-v2 straight to
   canonical in one hop, skipping raw, so it has nowhere to put them. Emitting
   raw is the fix, not an ontology change.
2. A Person's `schema:url` is a case of the above: it moves to a matching
   `PlatformProfile` when the host matches one, and is otherwise dropped.
3. An Article with no platform record gets no `pulse:Deposit`, and
   `ArticleShape` requires one. In the 120-repo corpus every article carries an
   Infoscience identifier and a publication date, so all 26 get a deposit — but
   a DOI-only article would still be non-conformant, with nowhere to put the
   date either (`ArticleShape` has no `schema:datePublished`).

Value formats change too, per the confirmed migration: `pulse:orcidIdentifier`,
`pulse:doi` and `pulse:repositoryHandle` go bare, while `pulse:ror` stays a URL
(§2.4 of ONTOLOGY_V3_REQUIREMENTS.md).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from git_metadata_extractor.mapping import load_policy, map_fields

_ONTOLOGY_POLICY = load_policy("policies.ontology")

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

logger = logging.getLogger(__name__)

_ORCID_BARE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[0-9X]$")
_DOI_BARE = re.compile(r"^10\.\d{4,9}/[-._;()/:a-zA-Z0-9]+$")


def _clean(value: Any) -> Any:
    """Drop the nulls and empty collections the v2 output is full of.

    v2 emits `"schema:citation": null` and `"pulse:discipline": []`; both are
    closed-shape violations in v3 if carried through as keys, and neither says
    anything.
    """
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if not _is_empty(v)}
    if isinstance(value, list):
        return [_clean(v) for v in value if not _is_empty(v)]
    return value


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (list, dict, str)) and not value)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _iri(value: Any) -> str | None:
    """The IRI behind either `"x"` or `{"@id": "x"}`."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        got = value.get("@id")
        return got if isinstance(got, str) and got else None
    return None


def _host_and_path(value: Any) -> tuple[str | None, list[str]]:
    iri = _iri(value)
    if not iri:
        return None, []
    parsed = urlparse(iri)
    host = (parsed.netloc or "").lower().removeprefix("www.")
    segments = [s for s in parsed.path.split("/") if s]
    return (host or None), segments


def bare_orcid(value: Any) -> str | None:
    """`https://orcid.org/0000-...` -> `0000-...`, or None if unrecognisable."""
    iri = _iri(value)
    if not iri:
        return None
    candidate = iri.rstrip("/").rsplit("/", maxsplit=1)[-1].upper()
    return candidate if _ORCID_BARE.match(candidate) else None


def bare_doi(value: Any) -> str | None:
    """`https://doi.org/10.x/y` -> `10.x/y`."""
    iri = _iri(value)
    if not iri:
        return None
    candidate = iri
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if candidate.lower().startswith(prefix):
            candidate = candidate[len(prefix) :]
            break
    return candidate if _DOI_BARE.match(candidate) else None


def bare_handle(value: Any) -> str | None:
    """`https://github.com/owner/name` -> `owner/name`; `owner/name` unchanged.

    Host-agnostic on purpose: a self-hosted GitLab repository handle is still
    `group/project`, and hardcoding `github.com` was a bug in the v2 code this
    replaces.
    """
    iri = _iri(value)
    if not iri:
        return None
    if "://" not in iri:
        return iri.strip("/") or None
    _host, segments = _host_and_path(iri)
    return "/".join(segments) or None


def profile_iri(
    platform: str,
    handle: str,
    *,
    instance: str | None = None,
    kind: str = "profile",
) -> str:
    """Stable, readable IRI for a platform or organization profile.

    Two segments carry identity beyond the handle, and both are load-bearing:

    - **`instance`**, when the host is not the platform's public one. `epfl` on
      gitlab.epfl.ch and `epfl` on gitlab.com are two organizations, and
      collapsing them is the bug patch 01 exists to prevent.
    - **`kind`**, because a `PlatformProfile` and an `OrganizationProfile` can
      share a platform *and* a handle. This pipeline routinely produces both
      for one GitHub org — a Person stub for the repo owner and the
      Organization itself. With one IRI for both, the second minted node
      silently replaced the first and left the organization pointing at a node
      of the wrong class, which `sh:class pulse:OrganizationProfile` rejects.
    """
    slug = platform.removeprefix("pulse:").lower()
    parts = ["urn:pulse", kind, slug]
    if instance:
        parts.append(instance)
    # GitHub logins are case-insensitive: one account, one profile IRI. The
    # spelling stays on `platformUsername` / `organizationHandle`.
    parts.append(handle.lower() if slug in _CASE_INSENSITIVE_PLATFORMS else handle)
    return ":".join(parts)


#: Platforms whose account handles are case-insensitive.
_CASE_INSENSITIVE_PLATFORMS = frozenset({"github"})


def _platform_for(value: Any) -> tuple[str | None, str | None, str | None]:
    """(platform, instance-or-None, configured handle segment) for a profile URL.

    The handle position matters: GitHub uses the first segment, while
    Infoscience uses `entities/{kind}/{uuid}`. Taking its first segment would
    produce the meaningless but SHACL-valid username "entities".
    """
    host, segments = _host_and_path(value)
    if not host or not segments:
        return None, None, None
    rule = _ONTOLOGY_POLICY.platforms.get(host)
    if rule is None:
        # A host we do not recognise: guessing the platform would put a wrong
        # `pulse:platform` on a closed shape, which is worse than no profile.
        return None, None, None
    # Non-default hosts distinguish accounts on separate platform instances.
    instance = None if rule.default_host else f"https://{host}"
    return rule.platform, instance, segments[rule.username_index]


def profile_urls(urls: Iterable[Any], handle_value: Any) -> list[dict[str, str]]:
    """A person's `schema:url` values that belong on one platform profile.

    A person's `schema:url` has no slot on the closed PersonShape, so it lands
    on the profile whose host it matches. Anything else is dropped, recorded as
    a known loss in the module docstring rather than forced into a property
    that does not mean it. Shared with `raw_projection`, so the substrate holds
    every URL the canonical output puts on a profile: the store-side canonical
    graph is built from the substrate and can only carry what it holds.
    """
    host = _host_and_path(handle_value)[0]
    matching = [u for u in urls if _host_and_path(u)[0] == host]
    return [{"@id": iri} for iri in (_iri(u) for u in matching) if iri]


def _platform_profile(
    *,
    handle_value: Any,
    subject_iri: str,
    urls: Iterable[Any] = (),
) -> dict[str, Any] | None:
    """One `pulse:PlatformProfile` for a person's platform identity."""
    platform, instance, handle = _platform_for(handle_value)
    if platform is None or not handle:
        return None

    profile: dict[str, Any] = map_fields(
        "canonical.platform_profile",
        {
            "id": profile_iri(platform, handle, instance=instance),
            "platform": platform,
            "platformUsername": [handle],
            "profileOf": {"@id": subject_iri},
        },
    )
    if instance:
        profile["pulse:platformInstance"] = {"@id": instance}

    matching = profile_urls(urls, handle_value)
    if matching:
        profile["schema:url"] = matching
    return profile


def _organization_profile(
    *,
    handle_value: Any,
    subject_iri: str,
) -> dict[str, Any] | None:
    """One `pulse:OrganizationProfile`. `pulse:organizationHandle` is required."""
    platform, instance, handle = _platform_for(handle_value)
    if platform is None or not handle:
        return None
    profile: dict[str, Any] = map_fields(
        "canonical.organization_profile",
        {
            "id": profile_iri(platform, handle, instance=instance, kind="org-profile"),
            "platform": platform,
            "organizationHandle": handle,
            "organizationProfileOf": {"@id": subject_iri},
        },
    )
    if instance:
        profile["pulse:platformInstance"] = {"@id": instance}
    return profile


# --------------------------------------------------------------------------
# per-type projections
# --------------------------------------------------------------------------

#: Properties carried straight through, per type. Everything absent from these
#: lists is either renamed below or deliberately dropped.
_PASSTHROUGH = _ONTOLOGY_POLICY.canonical_passthrough


def _base(node: Mapping[str, Any], node_type: str) -> dict[str, Any]:
    out: dict[str, Any] = {"@id": node["@id"], "@type": node_type}
    for key in _PASSTHROUGH.get(node_type, ()):
        if key in node and not _is_empty(node[key]):
            out[key] = node[key]
    return out


#: Flat person fields whose value is an account URL, one profile each. The
#: OpenAlex author id comes from `described_by_articles`: an author known only
#: by it still has a profile, which PersonShape's identity rule needs.
PERSON_PROFILE_KEYS = (
    "pulse:githubUsername",
    "pulse:infosciencePersonIdentifier",
    "pulse:openalexAuthorIdentifier",
)


def _project_person(node: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict]]:
    out = _base(node, "schema:Person")
    subject = out["@id"]
    profiles: list[dict[str, Any]] = []

    urls = _as_list(node.get("schema:url"))
    for key in PERSON_PROFILE_KEYS:
        profile = _platform_profile(
            handle_value=node.get(key),
            subject_iri=subject,
            urls=urls,
        )
        if profile is not None:
            profiles.append(profile)

    orcid = bare_orcid(node.get("pulse:orcidIdentifier"))
    if orcid:
        out["pulse:orcidIdentifier"] = [orcid]
    if profiles:
        out["pulse:hasProfile"] = [{"@id": p["@id"]} for p in profiles]
    return out, profiles


_ROR_ID = re.compile(r"^https://ror\.org/[0-9a-z]{9}$")


def organization_ror(node: Mapping[str, Any]) -> str | None:
    """Read a validated ROR identity without changing the node's reference ID.

    Late hybrid resolution deliberately retains UUID IDs to preserve inbound
    references, recording the accepted ROR in ``schema:identifier`` instead.
    Keep the same canonical URL grammar as the strict intermediate contract.
    """
    for field in ("@id", "schema:identifier"):
        candidate = _iri(node.get(field))
        if candidate and _ROR_ID.fullmatch(candidate):
            return candidate
    return None


def _project_organization(node: Mapping[str, Any]) -> tuple[dict, list[dict]]:
    out = _base(node, "org:Organization")

    # Re-derive `pulse:ror` from the id when the id *is* the ROR. v2's
    # `build_jsonld_output` strips a redundant `pulse:ror` in exactly that
    # case, because the v2.1.2 Organization shape was closed against it. v3
    # inverts the requirement: the identity `sh:or` is
    # `pulse:ror | pulse:hasOrganizationProfile`, so a ROR-identified
    # organization with the property stripped has no identity at all and
    # fails validation. Without this, every ROR org in the corpus violates.
    ror = organization_ror(node)
    if "pulse:ror" not in out and ror:
        out["pulse:ror"] = [ror]
    out.update(map_fields("canonical.organization_fields", node))
    profiles: list[dict[str, Any]] = []
    for key in (
        "pulse:githubOrganizationHandle",
        "pulse:infoscienceOrganizationIdentifier",
    ):
        profile = _organization_profile(
            handle_value=node.get(key),
            subject_iri=out["@id"],
        )
        if profile is not None:
            profiles.append(profile)

    # Fall back to the id itself when no handle property carried an identity.
    # An Infoscience org unit arrives with its `@id` *being* the identity and
    # nothing else to go on; without this it has neither `pulse:ror` nor a
    # profile and fails the OrganizationShape identity `sh:or`.
    if not profiles and "pulse:ror" not in out:
        profile = _organization_profile(
            handle_value=out["@id"],
            subject_iri=out["@id"],
        )
        if profile is not None:
            profiles.append(profile)

    if profiles:
        out["pulse:hasOrganizationProfile"] = [
            {"@id": p["@id"]} for p in profiles
        ]
    # `pulse:githubOrgFollowers` has no v3 property; see the module docstring.
    return out, profiles


def _project_repository(node: Mapping[str, Any]) -> dict[str, Any]:
    out = _base(node, "schema:SoftwareSourceCode")
    raw_handle = node.get("pulse:githubRepositoryHandle")
    handle = bare_handle(raw_handle)
    if handle:
        out["pulse:repositoryHandle"] = handle
    platform, instance, _first = _platform_for(raw_handle)
    # `pulse:platform` is required on RepositoryShape. Fall back to the id when
    # the handle is missing, since the id is a platform URL too.
    if platform is None:
        platform, instance, _first = _platform_for(out["@id"])
    if platform:
        out["pulse:platform"] = platform
    if instance:
        out["pulse:platformInstance"] = {"@id": instance}

    out.update(map_fields("canonical.repository_fields", node))
    return out


def deposit_iri(platform: str, internal_id: str) -> str:
    slug = platform.removeprefix("pulse:").lower()
    return f"urn:pulse:deposit:{slug}:{internal_id}"


def _deposit(node: Mapping[str, Any], article_iri: str) -> dict[str, Any] | None:
    """The platform record an article was found in.

    v3 puts `schema:datePublished` on the deposit, not the article: the
    abstract work has no single publication date, its platform records do.
    `ArticleShape` has no `schema:datePublished` at all, so the date is lost
    unless it moves here.

    Both `pulse:platform` and `schema:datePublished` are required, so a record
    missing either yields no deposit rather than an invalid one.
    """
    platform, instance, internal_id = _platform_for(
        node.get("pulse:infoscienceArticleIdentifier"),
    )
    published = node.get("schema:datePublished")
    if platform is None or not internal_id or _is_empty(published):
        return None

    deposit: dict[str, Any] = map_fields(
        "canonical.deposit",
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


def described_deposits(
    node: Mapping[str, Any],
    article_iri: str,
    *,
    mapping: str,
) -> list[dict[str, Any]]:
    """Deposits the flat article describes inline under `pulse:hasDeposit`.

    `described_by_articles` writes the OpenAlex record this way: the platform,
    its id there, the publication date and publisher it gives. The canonical
    projection reads the public payload, where only public keys survive, so
    the description travels under the property it becomes. A description
    without the platform, id or date `DepositShape` requires mints nothing.
    """
    deposits: list[dict[str, Any]] = []
    for described in _as_list(node.get("pulse:hasDeposit")):
        if not isinstance(described, dict):
            continue
        platform = described.get("pulse:platform")
        internal_id = described.get("pulse:platformInternalId")
        published = described.get("schema:datePublished")
        if not (
            isinstance(platform, str) and isinstance(internal_id, str) and internal_id
        ):
            continue
        if _is_empty(published):
            continue
        deposits.append(
            map_fields(
                mapping,
                {
                    "id": deposit_iri(platform, internal_id),
                    "platform": platform,
                    "platformInternalId": internal_id,
                    "datePublished": published,
                    "publisher": described.get("schema:publisher"),
                    "depositOf": {"@id": article_iri},
                },
            ),
        )
    return deposits


def citation_count_iri(doi: str, year: int | None = None) -> str:
    """An article's citation count, or one year of it: the same node in every run."""
    base = f"urn:pulse:citations:{doi.lower()}"
    return base if year is None else f"{base}:{year}"


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def citation_counts(node: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The article's `pulse:CitationCount` node, then its yearly nodes.

    Read from the article's inline `pulse:hasCitationCount`. Keyed by DOI (and
    year), so the unifier sees one node per article (and year) and keeps the
    latest reading. Nothing is minted without a DOI, or without both the count
    and its date: `CitationCountShape` requires the two together.
    """
    doi = bare_doi(
        node.get("schema:identifier") or node.get("pulse:doi") or node.get("@id"),
    )
    described = node.get("pulse:hasCitationCount")
    if isinstance(described, list):
        described = described[0] if described else None
    if not doi or not isinstance(described, dict):
        return []
    count = described.get("pulse:citationCount")
    date = described.get("pulse:citationCountDate")
    if not _is_count(count) or _is_empty(date):
        return []
    yearly: dict[str, dict[str, Any]] = {}
    for item in _as_list(described.get("pulse:hasYearlyCitationCount")):
        if not isinstance(item, dict):
            continue
        year = item.get("pulse:citationYear")
        year_count = item.get("pulse:citationCount")
        if not isinstance(year, int) or not _is_count(year_count):
            continue
        iri = citation_count_iri(doi, year)
        yearly[iri] = {
            "@id": iri,
            "@type": "pulse:YearlyCitationCount",
            "pulse:citationYear": year,
            "pulse:citationCount": year_count,
        }
    total: dict[str, Any] = {
        "@id": citation_count_iri(doi),
        "@type": "pulse:CitationCount",
        "pulse:citationCount": count,
        "pulse:citationCountDate": date,
    }
    if yearly:
        total["pulse:hasYearlyCitationCount"] = [{"@id": iri} for iri in yearly]
    return [total, *yearly.values()]


def article_companions(
    node: Mapping[str, Any],
    article_iri: str,
    *,
    deposit_mapping: str,
    first_deposit: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """An article's deposits (the one read from its fields first) and its
    citation count nodes (the count first, then its years)."""
    deposits: dict[str, dict[str, Any]] = {}
    for deposit in [
        first_deposit,
        *described_deposits(node, article_iri, mapping=deposit_mapping),
    ]:
        if deposit is not None:
            deposits.setdefault(deposit["@id"], deposit)
    return list(deposits.values()), citation_counts(node)


def _project_article(node: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict]]:
    out = _base(node, "schema:ScholarlyArticle")
    doi = bare_doi(node.get("schema:identifier") or node.get("pulse:doi"))
    if doi:
        out["pulse:doi"] = [doi]

    deposits, counts = article_companions(
        node,
        out["@id"],
        deposit_mapping="canonical.deposit",
        first_deposit=_deposit(node, out["@id"]),
    )
    if deposits:
        out["pulse:hasDeposit"] = [{"@id": d["@id"]} for d in deposits]
    if counts:
        out["pulse:hasCitationCount"] = [{"@id": counts[0]["@id"]}]
    return out, [*deposits, *counts]


#: Types projected without minting any companion nodes.
_PROJECTORS = {
    "schema:SoftwareSourceCode": _project_repository,
    "org:Membership": lambda n: _base(n, "org:Membership"),
    "pulse:Contribution": lambda n: _base(n, "pulse:Contribution"),
}

#: Types that mint companion nodes (profiles, deposits) alongside themselves.
_PAIR_PROJECTORS = {
    "schema:Person": _project_person,
    "org:Organization": _project_organization,
    "schema:ScholarlyArticle": _project_article,
}


def _link_authored_articles(nodes: list[dict[str, Any]]) -> None:
    """State each Person's `pulse:hasAuthoredArticle` from the articles' authors.

    The ontology declares it `owl:inverseOf schema:author`, so it adds no claim:
    an article already names its authors. It saves a reader of a Person node
    from searching every article. Only canonical states it; the raw layer keeps
    each assertion in the slice of the source that made it, and the platform a
    Person was found on did not say which articles they wrote.
    """
    persons = {
        node["@id"]: node for node in nodes if node.get("@type") == "schema:Person"
    }
    for node in nodes:
        if node.get("@type") != "schema:ScholarlyArticle":
            continue
        article = {"@id": node["@id"]}
        for author in _as_list(node.get("schema:author")):
            person = persons.get(_iri(author) or "")
            if person is None:
                continue
            authored = person.setdefault("pulse:hasAuthoredArticle", [])
            if article not in authored:
                authored.append(article)


def project_canonical(nodes: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Project a v2 `@graph` into the v3 canonical shapes.

    Returns a JSON-LD document. Profiles are minted as their own nodes, so the
    output is larger than the input in node count — that is the point of the
    model, not a bug.
    """
    projected: list[dict[str, Any]] = []
    minted: dict[str, dict[str, Any]] = {}
    skipped: dict[str, int] = {}

    for node in nodes:
        if not isinstance(node, dict) or not node.get("@id"):
            continue
        node_type = str(node.get("@type") or "")
        if node_type in _PAIR_PROJECTORS:
            out, profiles = _PAIR_PROJECTORS[node_type](node)
        elif node_type in _PROJECTORS:
            out, profiles = _PROJECTORS[node_type](node), []
        else:
            skipped[node_type or "(untyped)"] = skipped.get(node_type or "(untyped)", 0) + 1
            continue
        projected.append(_clean(out))
        for profile in profiles:
            # Two people can hold the same profile IRI only if they are the
            # same identity; last write wins and the graph stays single-noded.
            minted[profile["@id"]] = _clean(profile)

    if skipped:
        logger.info("canonical_projection: skipped unmapped types %s", skipped)

    _link_authored_articles(projected)
    return {"@graph": [*projected, *minted.values()]}


__all__ = [
    "PERSON_PROFILE_KEYS",
    "article_companions",
    "bare_doi",
    "bare_handle",
    "bare_orcid",
    "citation_count_iri",
    "citation_counts",
    "deposit_iri",
    "described_deposits",
    "profile_iri",
    "profile_urls",
    "project_canonical",
]
