"""Recover explicitly credited software authors from a repository's DESCRIPTION."""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from git_metadata_extractor.canonicalization.github import github_repo_iri
from git_metadata_extractor.canonicalization.orcid import (
    orcid_iri,
    valid_orcid_checksum,
)


class DocumentAuthor(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    orcid: str


def description_authors(text: str) -> tuple[list[DocumentAuthor], list[str]]:
    fields = re.findall(r"^Author:[ \t]*(.*(?:\n[ \t]+.*)*)", text, re.MULTILINE)
    if len(fields) != 1:
        return [], []
    authors = []
    unsupported = []
    # Commas also occur inside role lists and parenthesized annotations.
    unfolded = " ".join(fields[0].split())
    entries = re.findall(r"(?:[^,()\[\]]|\[[^\[\]]*\]|\([^()]*\))+", unfolded)
    if ",".join(entries) != unfolded:
        return [], []
    for entry in entries:
        match = re.fullmatch(
            r"([^<>\[\]()]+?)\s+\[([a-z, ]+)\](?:\s+\(([^()]*)\))?", entry.strip(),
        )
        if not match or "aut" not in {role.strip() for role in match[2].split(",")}:
            continue
        name = match[1].strip()
        if not any(char.isalpha() for char in name) or not all(
            char.isalpha() or char in " .-'\u2019" for char in name
        ):
            continue
        identifier = re.fullmatch(
            r"ORCID:\s*<(https://orcid\.org/[0-9Xx-]+)>", match[3] or "",
        )
        iri = orcid_iri(identifier[1]) if identifier else None
        if iri and valid_orcid_checksum(iri.rsplit("/", 1)[1]):
            authors.append(DocumentAuthor(name=name, orcid=iri))
            continue
        unsupported.append(name)
    return authors, unsupported


def _person_identity_fields(person: dict[str, Any]) -> tuple[Any, ...]:
    keys = ("pulse:githubUsername", "pulse:infosciencePersonIdentifier")
    identifiers = person.get("identifiers") or {}
    nested = identifiers if isinstance(identifiers, dict) else {}
    return (person.get("id"), *(person.get(key) for key in keys), *(nested.get(key) for key in keys))


def _index_person_orcids(persons: list[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """Index exact identities. A conflicting record makes its ORCIDs ambiguous."""
    index: dict[str, dict[str, Any] | None] = {}
    for person in persons:
        identifiers = person.get("identifiers")
        nested = identifiers.get("pulse:orcid") if isinstance(identifiers, dict) else None
        values = (person.get("id"), person.get("pulse:orcidIdentifier"), nested)
        identities = {identifier for value in values if (identifier := orcid_iri(value))}
        record = person if len(identities) == 1 and person.get("id") else None
        for identifier in identities:
            previous = index.setdefault(identifier, record)
            if previous is not None and (
                record is None or _person_identity_fields(previous) != _person_identity_fields(record)
            ):
                index[identifier] = None
    return index


def recover_document_authors(
    buckets: dict[str, list[dict[str, Any]]], repository: dict[str, Any] | None,
) -> list[str]:
    if not repository or not isinstance(repository.get("aux_files"), dict):
        return []
    text = repository["aux_files"].get("DESCRIPTION")
    url = github_repo_iri(repository.get("full_name"))
    if not isinstance(text, str) or not url:
        return []
    repo = next(
        (
            record
            for record in buckets.get("repositories", [])
            if url.casefold()
            in {
                str(record.get(key)).casefold()
                for key in ("id", "pulse:githubRepositoryHandle")
            }
        ),
        None,
    )
    if repo is None:
        return []
    authors, unsupported = description_authors(text)
    warnings = [
        f"DESCRIPTION author {name} lacks a supported ORCID in {url}."
        for name in unsupported
    ]
    names_by_orcid: dict[str, set[str]] = {}
    for author in authors:
        names_by_orcid.setdefault(author.orcid, set()).add(author.name)
    people_by_orcid = _index_person_orcids(buckets.get("persons", []))
    for author in dict.fromkeys(authors):
        person = people_by_orcid.get(author.orcid)
        ambiguous = person is None and author.orcid in people_by_orcid
        if ambiguous or len(names_by_orcid[author.orcid]) > 1:
            warnings.append(
                f"Conflicting identity evidence for DESCRIPTION author {author.orcid} in {url}.",
            )
            continue
        if person is None:
            person = {
                "id": author.orcid,
                "_document_author_origin": True,
                "type": "schema:Person",
                "shacl": "pulse:PersonShape",
                "identifiers": {"pulse:orcid": author.orcid, "uuid": str(uuid4())},
                "idSource": "pulse:orcid",
                "schema:name": author.name,
                "pulse:orcidIdentifier": author.orcid,
            }
            buckets.setdefault("persons", []).append(person)
        person["_document_author"] = {
            "repository": url,
            "document": "DESCRIPTION",
            "name": author.name,
            "orcid": author.orcid,
        }
        refs = repo.get("schema:author")
        if not isinstance(refs, list):
            refs = repo["schema:author"] = [refs] if refs else []
        if person["id"] not in refs:
            refs.append(person["id"])
    return warnings
