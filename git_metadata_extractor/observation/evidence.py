"""Request-local evidence, separate from the closed canonical entity schemas.

Queries prove retrieval, not derivation. Only a checked citation says a value
was copied from a query; equal values without a citation remain candidates.
Provider bodies and prompts are never exported or cached in this trace.

How a statement (one output triple) reaches the retrievals behind it:

- `prov:wasDerivedFrom`: a checked citation; the value was copied from that
  retrieval's response.
- `gme:matchingQuery`: candidates, never proof. A retrieval in reach of the
  emitting step whose response holds the value (in any spelling); for a
  literal a rule computed from a record (a type, a platform, a cleaned name),
  the retrieval that returned the record of the entity it describes; for a
  link to a node that exists only as part of its subject (a membership, a
  contribution, a profile, a deposit), the retrievals behind that node's own
  statements; for an entity whose internal `_evidence` names a retrieval and
  the value it read (a GitHub profile `company`), that retrieval.
- `prov:wasGeneratedBy` → `prov:used`: what a model decided rests on its
  inputs, not on a lookup returning the value. The model call's activity
  `prov:used` the retrievals its input was built from (the records of the
  entities it was shown, the repository context, prefetched evidence) and the
  tool calls it made. Its `gme:reason` and `gme:confidence` stay on the
  statement.
"""
# ruff: noqa: A002
# `property` is the public citation tool argument, matching RDF terminology.

from __future__ import annotations

import inspect
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy, deepcopy
from dataclasses import asdict, is_dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache, wraps
from hashlib import sha256
from threading import RLock
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Callable

CONTEXT = {
    "prov": "http://www.w3.org/ns/prov#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "schema": "http://schema.org/",
    "gme": "https://open-pulse.epfl.ch/extractor/provenance#",
    "pulse": "https://open-pulse.epfl.ch/ontology#",
    "org": "http://www.w3.org/ns/org#",
    "time": "http://www.w3.org/2006/time#",
}
VERSION = 1
_active: ContextVar[tuple[str, str] | None] = ContextVar(
    "gme_evidence_activity", default=None,
)
_query: ContextVar[dict[str, Any] | None] = ContextVar(
    "gme_evidence_query", default=None,
)
#: (run id, retrieval ids) the next model call takes as input; see `model_inputs`.
_inputs: ContextVar[tuple[str, tuple[str, ...]] | None] = ContextVar(
    "gme_evidence_inputs",
    default=None,
)
_SENSITIVE = re.compile(
    r"token|password|secret|authorization|api.?key|cookie|email", re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _digest(value: Any) -> str:
    return sha256(_json(value).encode()).hexdigest()


def _safe_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "[invalid-url]"
    host = parsed.netloc.rsplit("@", 1)[-1]
    # Rewrite only what needs redacting: re-encoding the rest turned the
    # quotes and brackets around a URL in a reason into `%27` and `%29`.
    query = parsed.query
    pairs = parse_qsl(query, keep_blank_values=True)
    if any(_SENSITIVE.search(k) or _EMAIL.search(v) for k, v in pairs):
        query = urlencode([
            (k, "[redacted]" if _SENSITIVE.search(k) else _EMAIL.sub("[redacted-email]", v))
            for k, v in pairs
        ])
    path = parsed.path
    if _EMAIL.search(unquote(path)):
        path = quote(_EMAIL.sub("[redacted-email]", unquote(path)), safe="/:@-._~")
    fragment = "" if _SENSITIVE.search(parsed.fragment) else parsed.fragment
    return urlunsplit((parsed.scheme, host, path, query, fragment))


def _safe(value: Any, key: str = "") -> Any:
    if _SENSITIVE.search(key):
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(k): _safe(v, str(k))
            for k, v in value.items()
            if not str(k).startswith("_")
        }
    if isinstance(value, (tuple, list)):
        return [_safe(v) for v in value[:100]]
    if isinstance(value, str):
        value = re.sub(r"https?://[^\s\"<>]+", lambda m: _safe_url(m[0]), value)
        value = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", value)
        value = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[redacted-email]", value)
        return value[:2000]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"<{type(value).__name__}>"


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(by_alias=True, mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


def _values(value: Any):
    value = _plain(value)
    if isinstance(value, dict):
        for key, item in value.items():
            if not _SENSITIVE.search(str(key)) and not str(key).startswith("_"):
                yield from _values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _values(item)
    elif value is not None:
        yield value


#: Infoscience record keys holding a bare UUID, and the kind of entity it names
#: (`canonicalization.infoscience` builds the same URLs).
_INFOSCIENCE_KEYS = {
    "infosciencePersonIdentifier": "person",
    "infoscienceOrgUnitIdentifier": "orgunit",
    "infosciencePublicationIdentifier": "publication",
}
_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def _source_url(key: str, value: str) -> str | None:
    if value.startswith(("https://", "http://")):
        url = _safe_url(value)
        return url if url.startswith(("https://", "http://")) else None
    if key == "doi" and value.startswith("10."):
        return "https://doi.org/" + value
    if key in {"orcid", "orcid_id"} and re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", value):
        return "https://orcid.org/" + value
    if key in {"ror", "ror_id"} and re.fullmatch(r"0[0-9a-z]{8}", value):
        return "https://ror.org/" + value
    if key in _INFOSCIENCE_KEYS and _UUID.fullmatch(value):
        return f"https://infoscience.epfl.ch/entities/{_INFOSCIENCE_KEYS[key]}/{value.lower()}"
    return None


def _sources(value: Any) -> set[str]:
    result = set()
    value = _plain(value)
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).startswith("_") or _SENSITIVE.search(str(key)):
                continue
            if key in {
                "id",
                "@id",
                "url",
                "uri",
                "html_url",
                "doi",
                "orcid",
                "ror",
                "identifier",
                "orcid_id",
                "ror_id",
                "infoscience_url",
                "profile_url",
                "record_url",
                *_INFOSCIENCE_KEYS,
            } and isinstance(item, str):
                url = _source_url(key, item)
                if url is not None:
                    result.add(url)
            result.update(_sources(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            result.update(_sources(item))
    return result


_NAME_KEYS = ("name", "legalName", "display_name", "title")


def _record_names(value: Any) -> dict[str, str]:
    """URL -> name of each record in a lookup result that has one identifying
    URL of its own and a name: what the source called the record it returned."""
    found: dict[str, str] = {}
    value = _plain(value)
    if isinstance(value, dict):
        own = {
            key: item for key, item in value.items()
            if isinstance(item, str) and not isinstance(item, bool)
        }
        urls = _sources(own)
        name = next(
            (own[key].strip() for key in _NAME_KEYS if isinstance(own.get(key), str) and own[key].strip()),
            None,
        )
        if name and len(urls) == 1:
            found[next(iter(urls))] = name
        for item in value.values():
            for url, other in _record_names(item).items():
                found.setdefault(url, other)
    elif isinstance(value, (list, tuple)):
        for item in value:
            for url, other in _record_names(item).items():
                found.setdefault(url, other)
    return found


def _normal(value: Any) -> Any:
    if isinstance(value, dict) and set(value) in ({"@id"}, {"id"}):
        return value.get("@id", value.get("id"))
    return value


# --- lineage ------------------------------------------------------------------
# Later steps re-emit triples in another form: an id rewritten by
# reconciliation, an ORCID URL made bare, a property renamed by the canonical
# projection, a profile node minted from a username. Such a triple keeps the
# origin of the one it was made from; the steps in between are recorded apart.

#: Properties naming the entity they sit on. Two entity dicts sharing one of
#: these values, or an `identifiers` value, are one entity under two ids.
_IDENTITY_KEYS = (
    "pulse:githubUsername",
    "pulse:orcidIdentifier",
    "pulse:orcid",
    "pulse:infosciencePersonIdentifier",
    "pulse:githubOrganizationHandle",
    "pulse:infoscienceOrganizationIdentifier",
    "pulse:ror",
    "pulse:githubRepositoryHandle",
    "schema:identifier",
    "schema:sameAs",
)
#: Inverse properties: a step stating one direction states the same fact.
_INVERSES = {
    "pulse:hasAuthoredArticle": "schema:author",
    "pulse:hasContribution": "schema:author",
    "pulse:hasProfile": "pulse:profileOf",
    "pulse:profileOf": "pulse:hasProfile",
    "pulse:hasOrganizationProfile": "pulse:organizationProfileOf",
    "pulse:organizationProfileOf": "pulse:hasOrganizationProfile",
    "pulse:hasDeposit": "pulse:depositOf",
    "pulse:depositOf": "pulse:hasDeposit",
    "org:hasUnit": "org:unitOf",
    "org:unitOf": "org:hasUnit",
    "pulse:owns": "pulse:ownedBy",
    "pulse:ownedBy": "pulse:owns",
}
_TOKEN_MIN = 6
_ID_PREFIXES = (
    "urn:pulse:",
    "https://orcid.org/",
    "http://orcid.org/",
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
    "https://ror.org/",
)
_ORCID_BARE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
_DOI_BARE = re.compile(r"^10\.\d{4,9}/\S+$")
_ROR_BARE = re.compile(r"^0[0-9a-z]{8}$")
_BARE_IDS = (
    (_ORCID_BARE, "https://orcid.org/"),
    (_DOI_BARE, "https://doi.org/"),
    (_ROR_BARE, "https://ror.org/"),
)
_DATE_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})T")
#: `_<step>_reason` / `_<step>_confidence`, stamped on entities by LLM steps.
_MARKER = re.compile(r"^_\w+?_(reason|confidence)$")
#: Links to a node that exists only as part of its subject. Such a link rests
#: on what the node rests on, so it carries the lookups of the node's statements.
_PART_LINKS = frozenset(
    {
        "org:hasMembership",
        "pulse:hasContribution",
        "pulse:hasProfile",
        "pulse:hasOrganizationProfile",
        "pulse:hasDeposit",
        "pulse:hasCitationCount",
        "pulse:hasYearlyCitationCount",
    },
)
#: Steps that apply rules; a model decision is traced through its inputs instead.
_RULE_KINDS = frozenset({"rule_based", "transformation"})
#: Keys of an `_evidence` record that describe it rather than hold read values.
_EVIDENCE_TAGS = frozenset({"retrieval", "source", "status"})
#: Shortest read value an `_evidence` record is matched on.
_EVIDENCE_MIN = 3
#: Keys of a model input that hold no retrieved value.
_INPUT_SKIP = frozenset({"type", "@type", "idSource", "shacl", "input_selection"})
# Passages: sampled 8-word shingles of long texts, so an excerpt of a retrieved
# text (a README cut to its head, cleaned of badges) is still recognised.
_WORD = re.compile(r"\w+")
_PASSAGE_WORDS = 8
_PASSAGE_CAP = 64


def _passages(text: str, *, cap: int | None = _PASSAGE_CAP) -> list[str]:
    """Fingerprints of `text`: one in sixteen of its 8-word shingles.

    Sampled by content, not position, so a text and an excerpt of it share
    the fingerprints of the words they share. `cap` keeps the first ones only.
    """
    words = _WORD.findall(text.casefold())
    found: list[str] = []
    for start in range(len(words) - _PASSAGE_WORDS + 1):
        digest = sha256(
            " ".join(words[start : start + _PASSAGE_WORDS]).encode(),
        ).hexdigest()
        if digest[0] == "0" and digest[:16] not in found:
            found.append(digest[:16])
            if cap is not None and len(found) >= cap:
                break
    return found


def _strings(value: Any, key: str = ""):
    """String leaves of a model input, internal (`_`) fields included."""
    if _SENSITIVE.search(key) or key in _INPUT_SKIP:
        return
    value = _plain(value)
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _strings(item, str(name))
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item, key)
    elif isinstance(value, str) and value.strip():
        yield value.strip()


def _forms(value: Any, *, paths: bool = False) -> list[Any]:
    """Spellings of one value that pipeline steps convert between.

    Identifier prefixes come and go (ORCID, DOI and ROR as URL or bare,
    `urn:pulse:`) and timestamps shrink to dates. With `paths`, a URL also
    yields its path and last segment: a GitHub handle or a record id read out
    of a profile or record URL.
    """
    value = _normal(value)
    forms = [value]
    if not isinstance(value, str):
        return forms
    text = value.strip()
    for candidate in [text, *_id_forms(text), *(_path_forms(text) if paths else [])]:
        if candidate and candidate not in forms:
            forms.append(candidate)
    return forms


def _id_forms(text: str) -> list[str]:
    """`text` without its identifier prefix, with one when bare, as a date."""
    found: list[str] = []
    lowered = text.lower()
    prefix = next((p for p in _ID_PREFIXES if lowered.startswith(p)), None)
    if prefix is not None:
        found.append(text[len(prefix):])
    base = next((base for pattern, base in _BARE_IDS if pattern.match(text)), None)
    if base is not None:
        found.append(base + text)
    match = _DATE_TIME.match(text)
    if match:
        found.append(match[1])
    # GitHub logins are case-insensitive and account IRIs are lowercased
    # (`canonicalization.github`): both spellings name one entity.
    if lowered.startswith(("https://github.com/", "http://github.com/")) and lowered != text:
        found.append(lowered)
    # A handle as profiles write it in free text (`company: "@CuspAI"`).
    handle = _ACCOUNT_URL.match(text)
    handle_text = handle[1] if handle else text
    if _HANDLE.fullmatch(handle_text):
        found.append("@" + handle_text)
    return found


_ACCOUNT_URL = re.compile(r"^https?://github\.com/([^/]+)/?$", re.IGNORECASE)
_HANDLE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){1,38}")


@lru_cache(maxsize=1)
def _vocabulary_forms() -> dict[str, tuple[str, ...]]:
    """Ontology terms and the registry labels a step maps onto them.

    A step that turns ROR's `education` into `pulse:University` states a value
    no lookup returned literally; these labels let the statement cite the
    lookup that returned the label."""
    from git_metadata_extractor.mapping import (  # noqa: PLC0415 - avoids import cycle
        load_policy,
    )

    try:
        rules = load_policy("policies.extraction").organization_rules
    except Exception:  # noqa: BLE001 - evidence must not fail an extraction
        return {}
    forms: dict[str, list[str]] = {}
    for rule in rules:
        forms.setdefault(rule.value, []).extend(rule.keywords)
    return {value: tuple(dict.fromkeys(keywords)) for value, keywords in forms.items()}


def _path_forms(text: str) -> list[str]:
    """The path of a URL and its last segment."""
    if not text.lower().startswith(("https://", "http://")):
        return []
    try:
        path = urlsplit(text).path.strip("/")
    except ValueError:
        return []
    if not path:
        return []
    last = path.rsplit("/", 1)[-1]
    # Shorter segments match by chance.
    return [path, last] if len(last) >= 3 else [path]  # noqa: PLR2004


def _iri_like(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("http://", "https://", "urn:"))


def _local(predicate: str) -> str:
    return predicate.rsplit(":", 1)[-1].casefold()


def _subject(entity: dict[str, Any]) -> str:
    return str(entity.get("@id") or entity.get("id"))


def _triples(entity: dict[str, Any], *, types: bool = True):
    """(subject, predicate, value) of one entity dict, `rdf:type` included."""
    subject = _subject(entity)
    if types:
        declared = entity.get("@type", entity.get("type"))
        for item in declared if isinstance(declared, list) else [declared]:
            if isinstance(item, str) and ":" in item:
                yield subject, "rdf:type", {"@id": item}
    for predicate, value in entity.items():
        if predicate.startswith(("_", "@")) or ":" not in predicate:
            continue
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                yield subject, predicate, item


def _references(entity: dict[str, Any]) -> list[str]:
    """IRIs an entity points at, in order: where a minted node came from."""
    subject = _subject(entity)
    found: list[str] = []
    for *_, item in _triples(entity, types=False):
        target = _normal(item)
        if _iri_like(target) and target != subject and target not in found:
            found.append(target)
    return found


def _markers(entity: dict[str, Any]) -> tuple[str | None, float | None]:
    """The reason and confidence a step stamped on an entity it decided."""
    reason: str | None = None
    confidence: float | None = None
    for key, value in entity.items():
        match = _MARKER.match(str(key))
        if match is None:
            continue
        if match[1] == "reason" and reason is None and isinstance(value, str) and value.strip():
            reason = value.strip()
        elif (
            match[1] == "confidence"
            and confidence is None
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            confidence = float(value)
    return reason, confidence


def _annotate(claim: dict[str, Any], reason: str | None, confidence: float | None) -> None:
    if reason and isinstance(reason, str) and reason.strip() and not claim.get("reason"):
        claim["reason"] = _safe(reason.strip())[:500]
    if (
        confidence is not None
        and isinstance(confidence, (int, float))
        and not isinstance(confidence, bool)
        and claim.get("confidence") is None
    ):
        claim["confidence"] = float(confidence)


@lru_cache(maxsize=1)
@lru_cache(maxsize=64)
def _functional_properties(types: frozenset[str]) -> frozenset[str]:
    """Local names (casefolded) of properties the canonical shapes allow once
    on an entity of these types. A property capped on one class (`schema:author`
    on a contribution) can repeat on another (an article)."""
    from git_metadata_extractor.schema.generated.canonical import (  # noqa: PLC0415
        SINGLE_VALUED_BY_TARGET_CLASS,
    )

    return frozenset(
        _local(prop)
        for target, props in SINGLE_VALUED_BY_TARGET_CLASS.items()
        if target in types
        for prop in props
    )


def _merged(first: list[str], second: list[str]) -> list[str]:
    return list(dict.fromkeys([*first, *second]))


def entities(value: Any):
    """Walk only live entity containers, never diagnostics/excluded entities."""
    if isinstance(value, dict):
        if value.get("id") or value.get("@id"):
            yield value
        else:
            for key, item in value.items():
                if not key.startswith("_") and key != "excluded_entities":
                    yield from entities(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from entities(item)


def state_entities(state: Any) -> list[dict[str, Any]]:
    if state.payload.get("@graph") is not None:
        return list(entities(state.payload["@graph"]))
    if state.assembled is not None:
        return list(
            entities([state.assembled.root_entity, *state.assembled.related_entities]),
        )
    if state.reconciled is not None:
        rec = state.reconciled
        return list(entities([rec.entities, rec.memberships, rec.contributions]))
    return list(entities(state.buckets))


class EvidenceTrace:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.activities: dict[str, dict[str, Any]] = {}
        self.queries: dict[str, dict[str, Any]] = {}
        self.claims: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.citations: dict[tuple[str, str, str, str], str] = {}
        self._lock = RLock()
        # Lookup structures over `claims` and `queries`, never exported.
        self._order: dict[tuple[str, str, str], int] = {}
        self._by_subject: dict[str, list[tuple[str, str, str]]] = {}
        self._by_form: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
        self._token_subjects: dict[str, set[str]] = {}
        self._subject_tokens: dict[str, set[str]] = {}
        self._subject_types: dict[str, set[str]] = {}
        self._query_order: dict[str, int] = {}
        self._query_values: dict[str, set[str]] = {}
        self._query_sources: dict[str, set[str]] = {}
        # Sources casefolded: GitHub handles are case-insensitive, and a
        # handle IRI built from a lowercased `@handle` names the same account.
        self._query_sources_loose: dict[str, set[str]] = {}
        self._query_passages: dict[str, set[str]] = {}
        self._record_names: dict[str, str] = {}

    def identifier(self, kind: str) -> str:
        return f"urn:pulse:run:{self.run_id}:{kind}:{uuid4()}"

    def record_name(self, url: str) -> str | None:
        """The name a successful lookup of this run gave the record at `url`."""
        with self._lock:
            self._index_queries()
            return self._record_names.get(url)

    def active_id(self) -> str | None:
        active = _active.get()
        return active[1] if active and active[0] == self.run_id else None

    def scope(self, activity_id: str | None = None) -> str | None:
        current = activity_id or self.active_id()
        while current:
            node = self.activities[current]
            if node["kind"] in {"llm", "rule_based", "refiner", "agent"}:
                return current
            parent = node.get("parent")
            if not parent:
                return current
            current = parent
        return None

    def eligible_queries(self, scope: str | None = None) -> list[dict[str, Any]]:
        scope = scope or self.scope()
        shared = {
            identifier
            for identifier, node in self.activities.items()
            if node["run_id"] == self.run_id
            and node["status"] == "success"
            and node["name"] in {"context_gather", "LLMContextSummaryAgentV2.run"}
        }
        return [
            q
            for q in list(self.queries.values())
            if q["status"] == "success"
            and (q["scope"] == scope or q["scope"] in shared)
        ]

    def available_sources(self) -> list[dict[str, Any]]:
        return [
            {"query_id": q["id"], "service": q["service"], "sources": q["sources"]}
            for q in self.eligible_queries()
        ]

    def valid_activity(self, identifier: str | None) -> bool:
        while identifier:
            node = self.activities.get(identifier, {})
            if node.get("status") in {"failed", "rejected"}:
                return False
            identifier = node.get("parent")
        return True

    def cite(
        self, *, property: str, value: Any, query_id: str, entity_id: str = "",
    ) -> dict[str, Any]:
        current = self.active_id()
        scope = self.scope()
        entity_id = entity_id or self.activities.get(scope, {}).get("entity_id", "")
        query = next((q for q in self.eligible_queries() if q["id"] == query_id), None)
        if (
            not current
            or not entity_id
            or not query
            or _digest(_normal(value)) not in query["values"]
        ):
            return {
                "accepted": False,
                "reason": "No matching value in a successful query available to this agent",
            }
        self.citations[(scope or "", entity_id, property, _digest(_normal(value)))] = (
            query_id
        )
        return {"accepted": True}

    def observe(
        self, payload: Any, *, entity_id: str = "", force: bool = False,
    ) -> None:
        current = self.active_id()
        if current is None:
            return
        node = self.activities[current]
        candidates = list(entities(payload))
        if not candidates and isinstance(payload, dict) and entity_id:
            candidates = [{"id": entity_id, **payload}]
        with self._lock:
            self._index_queries()
            scope = self.scope()
            eligible = self._eligible_ids(scope)
            for entity in candidates:
                self._register(entity)
            pending: dict[tuple[str, str, str], tuple[Any, dict[str, Any]]] = {}
            for entity in candidates:
                for subject, predicate, item in _triples(entity):
                    key = (subject, predicate, _digest(_normal(item)))
                    if key in pending or (
                        key in self.claims
                        and not force
                        and self.valid_activity(self.claims[key]["activity"])
                    ):
                        continue
                    pending[key] = (item, entity)
            # Only a pipeline step passes values along; agents and models
            # produce theirs, so their triples start a lineage of their own.
            parents = self._lineage(pending) if node["kind"] == "transformation" else {}
            families: dict[str, list[str]] = {}
            nodes = {_subject(entity) for entity in candidates}
            for key, (item, _entity) in pending.items():
                subject, predicate, digest = key
                if subject not in families:
                    families[subject] = self._family(subject)
                matches = self._matches(families[subject], item, eligible)
                parent = parents.get(key)
                if parent is not None:
                    claim = self._inherited(parent, current, matches)
                else:
                    cited = self.citations.get(
                        (scope or "", subject, predicate, digest),
                    )
                    matches = matches or self._computed_matches(
                        node["kind"] if not cited else "retrieved",
                        family=families[subject],
                        predicate=predicate,
                        item=item,
                        eligible=eligible,
                        batch=nodes,
                    )
                    claim = {
                        "activity": current,
                        "kind": "retrieved" if cited else node["kind"],
                        "query": cited,
                        "matches": matches,
                    }
                    self._note_replaced(claim, families[subject], key)
                self._add_claim(key, claim, item)
            self._attach_evidence(candidates)

    def decide(  # noqa: PLR0913 - one keyword per piece of the decision
        self,
        payload: Any,
        *,
        activity_id: str | None = None,
        reason: str | None = None,
        confidence: float | None = None,
        exclude: set[tuple[str, str, str]] | frozenset = frozenset(),
        entity_id: str = "",
    ) -> None:
        """Attribute the unclaimed triples of `payload` to the step that decided them.

        `activity_id` defaults to `decider()`: the model call that ran last
        under the current activity. `reason` and `confidence` default to the
        `_<step>_reason` / `_<step>_confidence` markers of each entity, or of
        the entity a link points at. A triple already claimed by another
        activity keeps that origin; one claimed by the decider gains the reason.
        """
        activity_id = activity_id or self.decider()
        node = self.activities.get(activity_id or "")
        if node is None:
            return
        candidates = list(entities(payload))
        if not candidates and isinstance(payload, dict) and entity_id:
            candidates = [{"id": entity_id, **payload}]
        with self._lock:
            self._index_queries()
            scope = self.scope(activity_id)
            eligible = self._eligible_ids(scope)
            marks: dict[str, tuple[str | None, float | None]] = {}
            for entity in candidates:
                self._register(entity)
                found = _markers(entity)
                if found != (None, None):
                    marks.setdefault(_subject(entity), found)
            for entity in candidates:
                for subject, predicate, item in _triples(entity):
                    digest = _digest(_normal(item))
                    key = (subject, predicate, digest)
                    if key in exclude:
                        continue
                    target = _normal(item)
                    own = marks.get(subject) or (
                        marks.get(target) if isinstance(target, str) else None
                    ) or (None, None)
                    why = reason if reason is not None else own[0]
                    certainty = confidence if confidence is not None else own[1]
                    existing = self.claims.get(key)
                    if existing is not None and self.valid_activity(existing["activity"]):
                        if existing["activity"] == activity_id:
                            _annotate(existing, why, certainty)
                        continue
                    cited = self.citations.get((scope or "", subject, predicate, digest))
                    family = self._family(subject)
                    claim = {
                        "activity": activity_id,
                        "kind": "retrieved" if cited else node["kind"],
                        "query": cited,
                        "matches": self._matches(family, item, eligible),
                    }
                    self._note_replaced(claim, family, key)
                    _annotate(claim, why, certainty)
                    self._add_claim(key, claim, item)
            self._attach_evidence(candidates)

    def decider(self, under: str | None = None) -> str | None:
        """The model call that ran last under `under` (default: the current
        activity), or `under` itself when no model was called."""
        under = under or self.active_id()
        if under is None:
            return None
        for identifier in reversed(list(self.activities)):
            node = self.activities[identifier]
            if (
                node["kind"] == "model"
                and node["status"] == "success"
                and self._descends(identifier, under)
            ):
                return identifier
        return under

    def inputs(self, payload: Any) -> list[str]:
        """The retrievals a model input `payload` was built from.

        An identifier or URL in it names a record: every retrieval that
        returned that record counts, wherever it was made. Any other string
        of six characters or more, and the passages of a long text (an
        excerpt, cleaned or cut), count only from retrievals in reach of the
        current step: the run's shared context, the step's own lookups and
        those of the stages around it. Tool calls made inside another model
        call never count.
        """
        with self._lock:
            self._index_queries()
            reach = self._input_reach(self.scope())
            found: set[str] = set()
            for text in _strings(payload):
                held: set[str] = set()
                for form in _forms(text):
                    found |= self._url_queries(form)
                    if isinstance(form, str) and len(form) >= _TOKEN_MIN:
                        held |= self._query_values.get(_digest(form), set())
                for passage in _passages(text, cap=None):
                    held |= self._query_passages.get(passage, set())
                found |= held & reach
            found = {q for q in found if not self._in_model_call(q)}
            return sorted(found, key=self._query_order.__getitem__)

    def triple_keys(self, payload: Any) -> set[tuple[str, str, str]]:
        return {
            (subject, predicate, _digest(_normal(item)))
            for entity in entities(payload)
            for subject, predicate, item in _triples(entity)
        }

    def _descends(self, identifier: str, ancestor: str) -> bool:
        current = self.activities.get(identifier, {}).get("parent")
        while current:
            if current == ancestor:
                return True
            current = self.activities.get(current, {}).get("parent")
        return False

    # --- claim bookkeeping ----------------------------------------------------

    def _add_claim(self, key: tuple[str, str, str], claim: dict[str, Any], item: Any) -> None:
        forms = _forms(item, paths=True)
        claim["forms"] = sorted({_digest(form) for form in forms})
        claim["loose"] = sorted(
            {_digest(form.casefold()) for form in forms if isinstance(form, str)},
        )
        self.claims[key] = claim
        self._index_claim(key)

    def _index_claim(self, key: tuple[str, str, str]) -> None:
        if key in self._order:
            return
        self._order[key] = len(self._order)
        subject = key[0]
        self._by_subject.setdefault(subject, []).append(key)
        claim = self.claims[key]
        for digest in claim.get("forms") or [key[2]]:
            self._by_form.setdefault((subject, digest), []).append(key)
        for digest in claim.get("loose") or []:
            self._by_form.setdefault((subject, "~" + digest), []).append(key)

    def _register(self, entity: dict[str, Any]) -> None:
        """Note the identity tokens of an entity, so its other ids are found."""
        subject = _subject(entity)
        declared = entity.get("@type", entity.get("type"))
        self._subject_types.setdefault(subject, set()).update(
            item for item in (declared if isinstance(declared, list) else [declared])
            if isinstance(item, str)
        )
        values: list[Any] = [subject]
        identifiers = entity.get("identifiers")
        if isinstance(identifiers, dict):
            values.extend(identifiers.values())
        for key in _IDENTITY_KEYS:
            value = entity.get(key)
            values.extend(value if isinstance(value, list) else [value])
        tokens = {
            form
            for value in values
            for form in _forms(value)
            if isinstance(form, str) and len(form) >= _TOKEN_MIN
        }
        self._subject_tokens.setdefault(subject, set()).update(tokens)
        for token in tokens:
            self._token_subjects.setdefault(token, set()).add(subject)

    def _family(self, subject: str) -> list[str]:
        """`subject` and the ids the same entity had or has elsewhere."""
        family = [subject]
        tokens = set(self._subject_tokens.get(subject, ()))
        tokens.update(
            form for form in _forms(subject) if isinstance(form, str) and len(form) >= _TOKEN_MIN
        )
        for form in _forms(subject):
            if isinstance(form, str) and form not in family and form in self._by_subject:
                family.append(form)
        for token in sorted(tokens):
            for other in sorted(self._token_subjects.get(token, ())):
                if other not in family:
                    family.append(other)
        return family

    def _valid_key(self, key: tuple[str, str, str]) -> bool:
        claim = self.claims.get(key)
        return claim is not None and self.valid_activity(claim["activity"])

    def _earliest(self, keys: Any) -> tuple[str, str, str] | None:
        valid = [key for key in keys if self._valid_key(key)]
        return min(valid, key=self._order.__getitem__) if valid else None

    def _creation(self, family: list[str]) -> tuple[str, str, str] | None:
        """The first claim made about an entity: the step that brought it in."""
        firsts = [
            first
            for subject in family
            if (first := next(
                (key for key in self._by_subject.get(subject, ()) if self._valid_key(key)),
                None,
            )) is not None
        ]
        return min(firsts, key=self._order.__getitem__) if firsts else None

    def _inherited(
        self, parent_key: tuple[str, str, str], current: str, matches: list[str],
    ) -> dict[str, Any]:
        parent = self.claims[parent_key]
        via = list(parent.get("via", []))
        if current != parent["activity"] and current not in via:
            via.append(current)
        claim = {
            "activity": parent["activity"],
            "kind": parent["kind"],
            "query": parent.get("query"),
            "matches": _merged(parent.get("matches", []), matches),
        }
        if parent.get("derived"):
            claim["derived"] = list(parent["derived"])
        if via:
            claim["via"] = via
        _annotate(claim, parent.get("reason"), parent.get("confidence"))
        return claim

    def _note_replaced(
        self, claim: dict[str, Any], family: list[str], key: tuple[str, str, str],
    ) -> None:
        """Record the lookups behind the value this claim replaces.

        A step that rewrites a single-valued property (a model trimming a role
        to its title, a resolver renaming an organization) states a value no
        lookup returned, but it worked from the value it replaces: the new
        statement is derived from that value's lookups. A claim that cites or
        matches a lookup of its own needs none. An entity whose type the trace
        never saw borrows nothing."""
        subject, predicate, _ = key
        members = list(dict.fromkeys([subject, *family]))
        types = frozenset(
            item for member in members for item in self._subject_types.get(member, ())
        )
        if (
            claim.get("query")
            or claim.get("matches")
            or _local(predicate) not in _functional_properties(types)
        ):
            return
        earlier = [
            candidate
            for member in members
            for candidate in self._by_subject.get(member, ())
            if candidate[1] == predicate and candidate != key and self._valid_key(candidate)
        ]
        for candidate in sorted(earlier, key=self._order.__getitem__, reverse=True):
            replaced = self.claims[candidate]
            found = [
                q
                for q in [
                    replaced.get("query"),
                    *replaced.get("derived", []),
                    *replaced.get("matches", []),
                ]
                if q
            ]
            if found:
                claim["derived"] = list(dict.fromkeys(found))
                return

    # --- lineage --------------------------------------------------------------

    def _lineage(  # noqa: C901, PLR0912 - three passes over one batch
        self, pending: dict[tuple[str, str, str], tuple[Any, dict[str, Any]]],
    ) -> dict[tuple[str, str, str], tuple[str, str, str]]:
        """Find, for each new triple a step emitted, the claim it was made from.

        1. Value: the same entity (under any of its ids) already had this value,
           or a spelling of it, under this property or a renamed one. A node the
           step minted looks at the entities it points at instead.
        2. Link: the inverse triple exists, or the link points at a membership or
           contribution of this entity, or at a node minted from it.
        3. Sibling: the other triples of a minted node share its origin.
        """
        families: dict[str, list[str]] = {}
        minted: dict[str, bool] = {}

        def family(subject: str) -> list[str]:
            if subject not in families:
                families[subject] = self._family(subject)
            return families[subject]

        def is_minted(subject: str) -> bool:
            if subject not in minted:
                minted[subject] = not any(self._by_subject.get(s) for s in family(subject))
            return minted[subject]

        parents: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        anchors: dict[str, tuple[str, str, str]] = {}

        def adopt(key: tuple[str, str, str], parent: tuple[str, str, str] | None) -> None:
            if parent is not None and parent != key:
                parents[key] = parent
                if is_minted(key[0]):
                    anchors.setdefault(key[0], parent)

        for key, (item, entity) in pending.items():
            subject, predicate, _ = key
            parent = self._value_parent(family(subject), predicate, item, key=key)
            if parent is None and is_minted(subject):
                for reference in _references(entity):
                    parent = self._value_parent(
                        family(reference), predicate, item, key=key, referenced=True,
                    )
                    if parent is not None:
                        break
            if parent is None:
                parent = self._identity_parent(family(subject), item)
            adopt(key, parent)

        for key, (item, _entity) in pending.items():
            target = _normal(item)
            if key in parents or not isinstance(target, str):
                continue
            subject, predicate, _ = key
            parent = None
            inverse = _INVERSES.get(predicate)
            if inverse is not None:
                parent = self._inverse_parent(family(target), inverse, family(subject))
            if parent is None and "__" in target:
                parts = {
                    form for part in target.split("__") for form in _forms(part)
                }
                if parts & set(family(subject)):
                    parent = anchors.get(target) or self._creation(family(target))
            if parent is None:
                parent = anchors.get(target)
            adopt(key, parent)

        for key in pending:
            if key not in parents and key[0] in anchors:
                parents[key] = anchors[key[0]]
        return parents

    def _value_parent(
        self,
        family: list[str],
        predicate: str,
        item: Any,
        *,
        key: tuple[str, str, str],
        referenced: bool = False,
    ) -> tuple[str, str, str] | None:
        same, renamed, other = self._holding(family, predicate, item, key)
        for candidates in (same, renamed):
            parent = self._earliest(candidates)
            if parent is not None:
                return parent
        value = _normal(item)
        if not other or isinstance(value, bool) or predicate == "rdf:type":
            return None
        if referenced:
            # A minted node copying a value from the entity it came from.
            allowed = isinstance(value, str) and len(value.strip()) >= 3  # noqa: PLR2004
        else:
            # A renamed property: a literal under a property new to the entity.
            allowed = not _iri_like(value) and not any(
                existing[1] == predicate
                for subject in family
                for existing in self._by_subject.get(subject, ())
            )
        return self._earliest(other) if allowed else None

    def _holding(
        self, family: list[str], predicate: str, item: Any, key: tuple[str, str, str],
    ) -> tuple[list, list, list]:
        """Claims of `family` holding a spelling of `item`: under `predicate`,
        under a property of the same local name, under any other property."""
        value = _normal(item)
        forms = list(_forms(item, paths=True))
        if _iri_like(value):
            # A reference to an entity that has other ids: match those too.
            for alias in self._family(value)[1:]:
                forms.extend(form for form in _forms(alias, paths=True) if form not in forms)
        digests = {_digest(form) for form in forms}
        loose = {"~" + _digest(form.casefold()) for form in forms if isinstance(form, str)}
        local = _local(predicate)
        ranked: tuple[list, list, list] = ([], [], [])
        for subject in family:
            for digest in digests:
                for candidate in self._by_form.get((subject, digest), ()):
                    if candidate != key:
                        rank = (
                            0 if candidate[1] == predicate
                            else 1 if _local(candidate[1]) == local
                            else 2
                        )
                        ranked[rank].append(candidate)
            for digest in loose:
                ranked[1].extend(
                    candidate
                    for candidate in self._by_form.get((subject, digest), ())
                    if candidate != key
                    and candidate[1] != predicate
                    and _local(candidate[1]) == local
                )
        return ranked

    def _identity_parent(self, family: list[str], item: Any) -> tuple[str, str, str] | None:
        """A value that is the entity's own id came with the entity.

        Ids are strings; an inline object (an article's deposit or citation
        count, described in place) is never one, and cannot be hashed.
        """
        ids = {form for subject in family for form in _forms(subject)}
        if any(isinstance(form, str) and form in ids for form in _forms(item)):
            return self._creation(family)
        return None

    def _inverse_parent(
        self, objects: list[str], inverse: str, subjects: list[str],
    ) -> tuple[str, str, str] | None:
        digests = {_digest(form) for subject in subjects for form in _forms(subject)}
        return self._earliest(
            candidate
            for target in objects
            for digest in digests
            for candidate in self._by_form.get((target, digest), ())
            if candidate[1] == inverse
        )

    # --- retrieval matching ---------------------------------------------------

    def _index_queries(self) -> None:
        for identifier, query in list(self.queries.items()):
            if (
                identifier in self._query_order
                or query.get("status") != "success"
                or "result_digest" not in query
            ):
                continue
            self._query_order[identifier] = len(self._query_order)
            for digest in query.get("values", ()):
                self._query_values.setdefault(digest, set()).add(identifier)
            for source in query.get("sources", ()):
                self._query_sources.setdefault(source, set()).add(identifier)
                self._query_sources_loose.setdefault(source.casefold(), set()).add(
                    identifier,
                )
            for passage in query.get("passages", ()):
                self._query_passages.setdefault(passage, set()).add(identifier)
            for url, name in (query.get("names") or {}).items():
                self._record_names.setdefault(url, name)

    def _eligible_ids(self, scope: str | None) -> set[str]:
        return {query["id"] for query in self.eligible_queries(scope)}

    def _url_queries(self, form: Any) -> set[str]:
        """Retrievals that returned the record at this URL, in any letter case."""
        if not isinstance(form, str) or not form.startswith(("https://", "http://")):
            return set()
        return self._query_sources.get(form, set()) | self._query_sources_loose.get(
            form.casefold(),
            set(),
        )

    def _related_queries(self, family: list[str]) -> set[str]:
        """Retrievals that returned a record of this entity, or name it."""
        anchors = {
            form
            for subject in family
            for part in subject.split("__")
            for form in _forms(part)
            if isinstance(form, str) and len(form) >= _TOKEN_MIN
        }
        related: set[str] = set()
        for anchor in anchors:
            related |= self._query_sources.get(anchor, set())
            related |= self._url_queries(anchor)
            related |= self._query_values.get(_digest(anchor), set())
        return related

    def _record_matches(self, family: list[str], eligible: set[str]) -> list[str]:
        """Retrievals in reach that returned the record of this entity."""
        found: set[str] = set()
        for subject in family:
            for form in _forms(subject):
                found |= self._url_queries(form)
        return sorted(found & eligible, key=self._query_order.__getitem__)

    def _computed_matches(  # noqa: PLR0913 - the step, the triple, and what is in reach
        self,
        kind: str,
        *,
        family: list[str],
        predicate: str,
        item: Any,
        eligible: set[str],
        batch: set[str],
    ) -> list[str]:
        """For a value a rule computed and no retrieval holds: the record of
        the entity it describes. Not for a type, nor for a link to an entity
        of the graph, which no single record states. Only rules compute; a
        model's decision rests on its inputs (`prov:used`)."""
        if (
            kind not in _RULE_KINDS
            or predicate == "rdf:type"
            or self._is_node(item, batch)
        ):
            return []
        return self._record_matches(family, eligible)

    def _is_node(self, item: Any, batch: set[str]) -> bool:
        """Whether `item` names an entity of the graph, not a value."""
        target = _normal(item)
        if not _iri_like(target):
            return False
        return target in batch or any(
            self._by_subject.get(s) for s in self._family(target)
        )

    def _attach_evidence(self, candidates: list[dict[str, Any]]) -> None:
        """Make the retrievals an entity's `_evidence` names candidates of its links."""
        for entity in candidates:
            records = entity.get("_evidence")
            found = self._evidence_queries(records) if isinstance(records, list) else []
            if not found:
                continue
            subject = _subject(entity)
            for _, predicate, item in _triples(entity, types=False):
                if not _iri_like(_normal(item)):
                    continue
                claim = self.claims.get((subject, predicate, _digest(_normal(item))))
                if claim is not None and self.valid_activity(claim["activity"]):
                    claim["matches"] = _merged(claim.get("matches", []), found)

    def _evidence_queries(self, records: list[Any]) -> list[str]:
        """Retrievals of the named service holding a value an evidence record read."""
        found: set[str] = set()
        for record in records:
            service = record.get("retrieval") if isinstance(record, dict) else None
            if not isinstance(service, str) or not service:
                continue
            held: set[str] = set()
            for key, value in record.items():
                if (
                    key in _EVIDENCE_TAGS
                    or not isinstance(value, str)
                    or len(value.strip()) < _EVIDENCE_MIN
                ):
                    continue
                for form in _forms(value):
                    held |= self._url_queries(form)
                    held |= self._query_values.get(_digest(form), set())
            found |= {q for q in held if self.queries[q]["service"] == service}
        return sorted(found, key=self._query_order.__getitem__)

    def _in_model_call(self, identifier: str) -> bool:
        """Whether a retrieval was made inside a model call (a tool call)."""
        current = self.queries[identifier].get("activity")
        while current:
            node = self.activities.get(current, {})
            if node.get("kind") == "model":
                return True
            current = node.get("parent")
        return False

    def _input_reach(self, scope: str | None) -> set[str]:
        """Retrievals a model input may have been built from (see `inputs`)."""
        around: set[str] = set()
        current = scope
        while current:
            around.add(current)
            current = self.activities.get(current, {}).get("parent")
        reach = self._eligible_ids(scope) | {
            q["id"]
            for q in self.queries.values()
            if q["status"] == "success" and q["scope"] in around
        }
        return {q for q in reach if q in self._query_order}

    def _used(self, identifier: str, node: dict[str, Any]) -> list[str]:
        """What an activity used: reused verdicts, and for a model call its
        inputs and the retrievals its tool calls made."""
        used = list(node.get("reused") or [])
        if node["kind"] == "model":
            used.extend(q for q in node.get("inputs") or [] if q in self.queries)
            used.extend(
                q["id"]
                for q in self.queries.values()
                if q["status"] == "success"
                and q.get("activity")
                and (
                    q["activity"] == identifier
                    or self._descends(q["activity"], identifier)
                )
            )
        return list(dict.fromkeys(used))

    def _matches(self, family: list[str], item: Any, eligible: set[str]) -> list[str]:
        """Successful retrievals holding this value: those the emitting agent
        could see, those about the same entity, and those that returned the
        record a reference points at."""
        forms = _forms(item)
        found: set[str] = set()
        for form in forms:
            found |= self._query_values.get(_digest(form), set())
        hits = found & eligible
        if found - hits:
            hits |= found & self._related_queries(family)
        for form in forms:
            hits |= self._url_queries(form)
        # A vocabulary term a step read off a registry label (ROR `education`
        # → University) holds only in that registry's record of this entity.
        labels = _vocabulary_forms().get(_normal(item)) if isinstance(_normal(item), str) else None
        if labels and not hits:
            related = self._related_queries(family)
            for label in labels:
                hits |= self._query_values.get(_digest(label), set()) & related
        return sorted(hits, key=self._query_order.__getitem__)

    def start_query(
        self, service: str, arguments: Any, *, status: str = "running",
    ) -> dict[str, Any]:
        query = {
            "id": self.identifier("query"),
            "activity": self.active_id(),
            "scope": self.scope(),
            "service": service,
            "arguments": _safe(arguments),
            "started": _now(),
            "status": status,
            "sources": [],
            "values": [],
            "cache_hit": False,
        }
        with self._lock:
            self.queries[query["id"]] = query
        return query

    def snapshot(self) -> dict[str, Any]:
        """Serializable cache packet; retains origin run IDs, never provider bodies."""
        with self._lock:
            scope = self.scope()
            owned = {scope} if scope else set()
            for identifier, node in self.activities.items():
                if node.get("parent") in owned:
                    owned.add(identifier)
            queries = {q["id"]: deepcopy(q) for q in self.eligible_queries()}
            # Include failed/attempted queries as history too, but not candidates.
            queries.update(
                {i: deepcopy(q) for i, q in self.queries.items() if q["scope"] in owned},
            )
            needed = owned | {q["activity"] for q in queries.values() if q["activity"]}
            for identifier in list(needed):
                parent = self.activities[identifier].get("parent")
                while parent:
                    needed.add(parent)
                    parent = self.activities[parent].get("parent")
            activities = {i: deepcopy(self.activities[i]) for i in needed}
            # The cache write itself witnesses a complete, validated result.
            for node in activities.values():
                if node["status"] == "running":
                    node.update(status="success", ended=_now())
            return {
                "version": VERSION,
                "activities": activities,
                "queries": queries,
                "claims": [
                    [list(k), deepcopy(v)]
                    for k, v in self.claims.items()
                    if v["activity"] in owned
                ],
            }

    def restore(self, packet: Any) -> None:
        if not isinstance(packet, dict) or packet.get("version") != VERSION:
            return
        with self._lock:
            for identifier, node in packet.get("activities", {}).items():
                self.activities.setdefault(identifier, deepcopy(node))
            for identifier, node in packet.get("queries", {}).items():
                self.queries.setdefault(identifier, deepcopy(node))
            for key, value in packet.get("claims", []):
                self.claims[tuple(key)] = deepcopy(value)
                self._index_claim(tuple(key))

    def _activity_nodes(self) -> list[dict[str, Any]]:
        nodes = []
        for identifier, activity_node in self.activities.items():
            if activity_node["status"] == "running":
                continue
            node = {
                "@id": identifier,
                "@type": "prov:Activity",
                "schema:name": activity_node["name"],
                "gme:kind": activity_node["kind"],
                "gme:status": activity_node["status"],
                "prov:startedAtTime": activity_node["started"],
                "prov:wasInformedBy": {
                    "@id": activity_node.get("parent")
                    or f"urn:pulse:run:{activity_node['run_id']}",
                },
            }
            if activity_node.get("ended"):
                node["prov:endedAtTime"] = activity_node["ended"]
            for key in ("model", "provider", "cache_hit", "tokens_prompt", "tokens_completion", "requests", "tool_calls", "mapping_version", "mapping_fingerprint", "source_contract", "target_contract"):
                if activity_node.get(key) is not None:
                    node[f"gme:{key}"] = activity_node[key]
            used = self._used(identifier, activity_node)
            if used:
                node["prov:used"] = [{"@id": i} for i in used]
            agent_id = "urn:pulse:software-agent:" + _digest(
                [
                    activity_node["name"],
                    activity_node.get("model"),
                    activity_node.get("provider"),
                ],
            )
            node["prov:wasAssociatedWith"] = {"@id": agent_id}
            nodes.append(node)
            nodes.append(
                {
                    "@id": agent_id,
                    "@type": "prov:Agent",
                    "schema:name": activity_node["name"],
                },
            )
        return nodes

    def _query_nodes(self) -> list[dict[str, Any]]:
        nodes = []
        for query in self.queries.values():
            node = {
                "@id": query["id"],
                "@type": ["prov:Activity", "gme:Retrieval"],
                "gme:service": query["service"],
                "gme:status": query["status"],
                "gme:arguments": {"@value": query["arguments"], "@type": "@json"},
                "gme:source": [{"@id": s} for s in query["sources"]],
                "prov:startedAtTime": query["started"],
                "gme:cache_hit": query["cache_hit"],
            }
            if query.get("ended"):
                node["prov:endedAtTime"] = query["ended"]
            if query.get("outcome"):
                node["gme:outcome"] = query["outcome"]
            if query.get("fetched_at"):
                node["gme:fetchedAt"] = query["fetched_at"]
            if query["activity"]:
                node["prov:wasInformedBy"] = {"@id": query["activity"]}
            if query.get("result_digest"):
                node["gme:resultDigest"] = query["result_digest"]
            nodes.append(node)
        return nodes

    def _assertion_nodes(self, final_nodes: Any) -> list[dict[str, Any]]:
        nodes = []
        lookups: dict[str, list[str]] = {}
        for entity in entities(final_nodes):
            subject = _subject(entity)
            for _, predicate, item in _triples(entity, types=False):
                nodes.append(self._statement(subject, predicate, item))
            # Typed last, so a reader taking the first statement of an entity
            # still gets one of its properties.
            declared = entity.get("@type")
            nodes.extend(
                self._statement(subject, "rdf:type", {"@id": item})
                for item in (declared if isinstance(declared, list) else [declared])
                if isinstance(item, str) and item
            )
        for node in nodes:
            found = lookups.setdefault(node["rdf:subject"]["@id"], [])
            for key in ("prov:wasDerivedFrom", "gme:matchingQuery"):
                found.extend(
                    q["@id"] for q in node.get(key, ()) if q["@id"] not in found
                )
        for node in nodes:
            # A link to a membership, profile, … rests on what that node rests on.
            target = _normal(node["rdf:object"])
            if (
                node["rdf:predicate"]["@id"] in _PART_LINKS
                and "prov:wasGeneratedBy" in node
                and isinstance(target, str)
            ):
                derived = {q["@id"] for q in node.get("prov:wasDerivedFrom", ())}
                own = [q["@id"] for q in node.get("gme:matchingQuery", ())]
                seen = {self._query_signature(q) for q in [*derived, *own]}
                extra = self._distinct_queries(
                    (q for q in lookups.get(target, ()) if q not in derived and q not in own),
                    seen,
                )
                if extra:
                    node["gme:matchingQuery"] = [{"@id": q} for q in [*own, *extra]]
        return nodes

    def _query_signature(self, identifier: str) -> tuple[Any, ...]:
        """What a lookup asked and got: one call repeated (a cache hit, a
        retry) has one signature, and a statement cites it once."""
        query = self.queries.get(identifier)
        if query is None:
            return (identifier,)
        return (
            query.get("service"),
            _json(query.get("arguments")),
            query.get("result_digest") or query.get("status"),
        )

    def _distinct_queries(self, identifiers: Any, seen: set[tuple[Any, ...]]) -> list[str]:
        """`identifiers` minus repeats of a lookup already in `seen` (updated)."""
        distinct = []
        for identifier in identifiers:
            signature = self._query_signature(identifier)
            if signature in seen:
                continue
            seen.add(signature)
            distinct.append(identifier)
        return distinct

    def _statement(self, subject: str, predicate: str, item: Any) -> dict[str, Any]:
        key = (subject, predicate, _digest(_normal(item)))
        claim = self.claims.get(key)
        if claim and not self.valid_activity(claim["activity"]):
            claim = None
        node = {
            "@id": f"urn:pulse:run:{self.run_id}:assertion:{_digest(key)}",
            "@type": "rdf:Statement",
            "rdf:subject": {"@id": subject},
            "rdf:predicate": {"@id": predicate},
            "rdf:object": item
            if not isinstance(item, dict) or "@id" in item
            else {"@value": item, "@type": "@json"},
            "gme:evidenceKind": claim["kind"] if claim else "unattributed",
        }
        if not claim:
            return node
        node["prov:wasGeneratedBy"] = {"@id": claim["activity"]}
        sources = [claim["query"]] if claim.get("query") else []
        seen = {self._query_signature(claim["query"])} if claim.get("query") else set()
        # A rewritten value comes from the lookups of the value it replaced.
        sources += self._distinct_queries(claim.get("derived", []), seen)
        if sources:
            node["prov:wasDerivedFrom"] = [{"@id": q} for q in sources]
        candidates = self._distinct_queries(
            (q for q in claim.get("matches", []) if q != claim.get("query")), seen,
        )
        if candidates:
            node["gme:matchingQuery"] = [{"@id": q} for q in candidates]
        steps = [
            step
            for step in claim.get("via", [])
            if self.activities.get(step, {}).get("status") not in (None, "running")
        ]
        if steps:
            node["gme:transformedBy"] = [{"@id": step} for step in steps]
        if claim.get("reason"):
            node["gme:reason"] = claim["reason"]
        if claim.get("confidence") is not None:
            node["gme:confidence"] = claim["confidence"]
        return node

    def document(
        self, final_nodes: Any, *, context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        nodes = [
            *self._activity_nodes(),
            *self._query_nodes(),
            *self._assertion_nodes(final_nodes),
        ]
        # An agent can be invoked many times; only one description per IRI.
        return {
            "@context": {**CONTEXT, **(context or {})},
            "@graph": list({n["@id"]: n for n in nodes}.values()),
        }


def get_trace() -> EvidenceTrace | None:
    from git_metadata_extractor.observation.query_log import (  # noqa: PLC0415 - avoids import cycle
        query_log_var,
    )

    log = query_log_var.get()
    return log.evidence if log is not None else None


@contextmanager
def activity(
    name: str,
    *,
    kind: str,
    entity_id: str = "",
    model: str | None = None,
    provider: str | None = None,
):
    trace = get_trace()
    if trace is None:
        yield None
        return
    parent = trace.active_id()
    identifier = trace.identifier("activity")
    node = {
        "name": name,
        "kind": kind,
        "entity_id": entity_id,
        "run_id": trace.run_id,
        "parent": parent,
        "started": _now(),
        "status": "running",
    }
    if model:
        node.update(model=model, provider=provider)
    pending = _inputs.get()
    if kind == "model" and pending is not None and pending[0] == trace.run_id:
        node["inputs"] = list(pending[1])
    trace.activities[identifier] = node
    token = _active.set((trace.run_id, identifier))
    # The inputs belong to this call, not to a model it may call in turn.
    inputs_token = _inputs.set(None) if kind == "model" else None
    try:
        yield node
    except BaseException:
        node["status"] = "failed"
        raise
    else:
        if node["status"] == "running":
            node["status"] = "success"
    finally:
        node["ended"] = _now()
        if inputs_token is not None:
            _inputs.reset(inputs_token)
        _active.reset(token)


@contextmanager
def model_inputs(payload: Any):
    """The model call started inside takes `payload` as its input.

    The retrievals `payload` was built from (see `EvidenceTrace.inputs`) become
    that call's `prov:used`, beside the tool calls it makes. Resolved on entry,
    from the retrievals made so far. Without a trace this does nothing.
    """
    trace = get_trace()
    if trace is None:
        yield
        return
    token = _inputs.set((trace.run_id, tuple(trace.inputs(payload))))
    try:
        yield
    finally:
        _inputs.reset(token)


def decider() -> str | None:
    """The model call that ran last under the current activity, else the activity.

    Capture it right after an LLM call, inside the activity wrapping it, and
    pass it to `Decision` when the answer is applied later.
    """
    trace = get_trace()
    return trace.decider() if trace is not None else None


class Decision:
    """Triples a model decision adds to a graph, attributed when `record` is called.

    `payload` is called now and again at `record`, so lists the decision
    replaces are seen. Triples present at the start keep their origin.
    `reason` and `confidence` default to each entity's `_<step>_reason` and
    `_<step>_confidence` markers. Without a trace this does nothing.
    """

    def __init__(
        self,
        payload: Callable[[], Any],
        *,
        activity_id: str | None = None,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        self._trace = get_trace()
        self._payload = payload
        self._reason = reason
        self._confidence = confidence
        self._activity_id = None
        self._before: set[tuple[str, str, str]] = set()
        if self._trace is not None:
            self._activity_id = activity_id or self._trace.decider()
            self._before = self._trace.triple_keys(payload())

    def record(self) -> None:
        if self._trace is None or self._activity_id is None:
            return
        self._trace.decide(
            self._payload(),
            activity_id=self._activity_id,
            reason=self._reason,
            confidence=self._confidence,
            exclude=self._before,
        )


def mark_cache_hit(*, fetched_at: float | None = None) -> None:
    """Note that the current query was served from the provider cache.

    `fetched_at` is when the cached response was originally fetched (epoch
    seconds), or `None` when the cache does not know. Every hit inside one query
    is kept, because one provider call can read several cached responses.
    """
    query = _query.get()
    if query is not None:
        query["cache_hit"] = True
        query.setdefault("cached_fetches", []).append(fetched_at)


def _fetched_at(query: dict[str, Any]) -> str | None:
    """When the data behind a successful query was fetched from its source.

    The call's own end time when nothing came from the cache. Otherwise the
    oldest cached fetch, since the answer is no fresher than its oldest part,
    and unknown if any cached part has no recorded fetch time.
    """
    cached = query.get("cached_fetches")
    if not cached:
        return query.get("ended")
    if any(moment is None for moment in cached):
        return None
    return datetime.fromtimestamp(min(cached), timezone.utc).isoformat()


#: Failure outcomes, by provider exception. A not-found is an answer: the
#: source was asked and holds no such record. The others are not answers.
_FAILURE_OUTCOMES = (
    ("ProviderNotFoundError", "not_found"),
    ("ProviderRateLimitError", "rate_limited"),
    ("ProviderPermissionError", "denied"),
)


def failure_outcome(error: BaseException) -> str:
    """Classify a failed provider call. Matched by class name to avoid an import cycle."""
    names = {kind.__name__ for kind in type(error).__mro__}
    return next(
        (outcome for name, outcome in _FAILURE_OUTCOMES if name in names),
        "error",
    )


class _ObservedProvider:
    def __init__(self, provider: Any, name: str) -> None:
        self._provider = provider
        self._name = name

    def __getattr__(self, name: str) -> Any:  # noqa: C901 - sync and async observation share this boundary
        method = getattr(self._provider, name)
        if (
            not callable(method)
            or name.startswith("_")
            or name in {"close", "health", "is_available"}
        ):
            return method

        @wraps(method)
        def call(*args, **kwargs):
            trace = get_trace()
            if trace is None:
                return method(*args, **kwargs)
            try:
                arguments = dict(
                    inspect.signature(method).bind(*args, **kwargs).arguments,
                )
            except (ValueError, TypeError):
                arguments = {"args": args, **kwargs}
            query = trace.start_query(f"{self._name}.{name}", arguments)

            def finish(result):
                payload = _plain(result)
                if isinstance(payload, dict) and (
                    payload.get("error") or payload.get("fetched") is False
                ):
                    query.update(status="failed", ended=_now(), outcome="error")
                    return result
                query.update(
                    status="success",
                    ended=_now(),
                    sources=sorted(_sources(result)),
                    names=_record_names(result),
                    values=sorted({_digest(v) for v in _values(result)}),
                    passages=sorted(
                        {
                            p
                            for v in _values(result)
                            if isinstance(v, str)
                            for p in _passages(v)
                        },
                    ),
                    result_digest=_digest(_plain(result)),
                )
                query["fetched_at"] = _fetched_at(query)
                return result

            async def async_call():
                token = _query.set(query)
                try:
                    return finish(await method(*args, **kwargs))
                except BaseException as error:
                    query.update(
                        status="failed",
                        ended=_now(),
                        outcome=failure_outcome(error),
                    )
                    raise
                finally:
                    _query.reset(token)

            if inspect.iscoroutinefunction(method):
                return async_call()
            token = _query.set(query)
            try:
                return finish(method(*args, **kwargs))
            except BaseException as error:
                query.update(
                    status="failed",
                    ended=_now(),
                    outcome=failure_outcome(error),
                )
                raise
            finally:
                _query.reset(token)

        if inspect.iscoroutinefunction(method):
            @wraps(method)
            async def async_wrapper(*args, **kwargs):
                return await call(*args, **kwargs)

            return async_wrapper
        return call


def observe_provider(provider: Any, name: str) -> Any:
    return (
        provider
        if isinstance(provider, _ObservedProvider)
        else _ObservedProvider(provider, name)
    )


def observe_providers(providers: Any) -> Any:
    if get_trace() is None or not isinstance(providers, BaseModel):
        return providers
    return providers.model_copy(
        update={
            name: observe_provider(getattr(providers, name), name)
            for name in type(providers).model_fields
            if getattr(providers, name) is not None
        },
    )


def observe_tool(tool: Any) -> Any:
    """Keep Pydantic AI's schema/flags intact while observing its result boundary."""
    function = getattr(tool, "function", tool)
    name = getattr(tool, "name", None) or getattr(function, "__name__", "tool")
    wrapped = getattr(
        _ObservedProvider(SimpleNamespace(**{name: function}), "tool"), name,
    )
    if hasattr(tool, "function_schema"):
        observed = copy(tool)
        observed.function = wrapped
        observed.function_schema = replace(tool.function_schema, function=wrapped)
        return observed
    return wrapped


def evidence_tools() -> list[Any]:
    # Some models (Qwen4) invent arguments when a call to a tool without any is
    # forced. Accept and ignore them: rejecting the call fails the whole agent.
    def list_source_evidence(**_ignored: Any) -> list[dict[str, Any]]:
        """List successful retrieval query IDs and record URLs available to this agent. Takes no arguments."""
        trace = get_trace()
        return trace.available_sources() if trace else []

    def cite_source(
        *, property: str, value: str | int | float | bool, query_id: str, entity_id: str = "",  # noqa: PYI041 - JSON int and float hashes differ
    ) -> dict[str, Any]:
        """Cite a retrieved scalar value for an output property (e.g. schema:name).

        Use a query_id from list_source_evidence. Supply the output entity_id
        when creating an entity. Only cite a value you copied, never an inference.
        The server rejects values absent from the query's actual response.
        """
        trace = get_trace()
        return (
            trace.cite(
                property=property, value=value, query_id=query_id, entity_id=entity_id,
            )
            if trace
            else {"accepted": False}
        )

    return [list_source_evidence, cite_source]
