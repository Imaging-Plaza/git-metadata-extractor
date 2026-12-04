"""Primary scholarly adapters over the sources service's strict snapshot API."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from git_metadata_extractor.providers.base import (
    InfoscienceProvider,
    InfosciencePublicationRecord,
    ORCIDProvider,
    ORCIDRecord,
    ORCIDSearchHit,
    ProviderError,
    RORProvider,
)
from git_metadata_extractor.providers.sources_service import record_source_gap

if TYPE_CHECKING:
    from git_metadata_extractor.providers.sources_service import SourcesClient


class _SnapshotProvider:
    provider_name: str

    def __init__(self, client: SourcesClient):
        super().__init__()
        self.client = client

    def _record(self, method: str, payload: dict) -> dict[str, Any]:
        result = self.client.snapshot_lookup(self.provider_name, method, payload)
        if not isinstance(result, dict):
            message = f"Invalid snapshot response for {self.provider_name}.{method}"
            record_source_gap(message)
            raise ProviderError(message)
        return result

    def _records(self, method: str, payload: dict) -> list[dict[str, Any]]:
        result = self.client.snapshot_lookup(self.provider_name, method, payload)
        if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
            message = f"Invalid snapshot response for {self.provider_name}.{method}"
            record_source_gap(message)
            raise ProviderError(message)
        return result


class SnapshotRORProvider(_SnapshotProvider, RORProvider):
    provider_name = "ror"

    def get_organization(self, ror_id: str) -> dict[str, Any]:
        return self._record("get_organization", {"ror_id": ror_id})

    def search_organizations(self, query: str) -> list[dict[str, Any]]:
        return self._records("search_organizations", {"query": query})


class SnapshotORCIDProvider(_SnapshotProvider, ORCIDProvider):
    provider_name = "orcid"

    def get_person_by_orcid(self, orcid_id: str) -> ORCIDRecord:
        return cast("ORCIDRecord", self._record("get_person_by_orcid", {"orcid_id": orcid_id}))

    def search_persons(self, query: str, *, rows: int = 50, start: int = 0) -> list[ORCIDSearchHit]:
        return cast("list[ORCIDSearchHit]", self._records(
            "search_persons", {"query": query, "rows": rows, "start": start},
        ))


def last_name_first(name: str) -> str | None:
    """``"Ada M. Lovelace"`` as ``"Lovelace, Ada M."``, the order Infoscience stores.

    None when there is nothing to reorder: one word, or a name that already
    has a comma. Particles stay with the given names (``"Ludwig van
    Beethoven"`` becomes ``"Beethoven, Ludwig van"``), so such names still
    depend on the query as given.
    """
    tokens = name.split()
    if len(tokens) < 2 or "," in name:  # noqa: PLR2004 - a given and a family name
        return None
    return f"{tokens[-1]}, {' '.join(tokens[:-1])}"


def _person_key(record: dict[str, Any]) -> str:
    key = record.get("infosciencePersonIdentifier") or record.get("profileUrl")
    return str(key) if key else json.dumps(record, sort_keys=True, default=str)


class SnapshotInfoscienceProvider(_SnapshotProvider, InfoscienceProvider):
    provider_name = "infoscience"

    def search_person(self, query: str) -> list[dict[str, Any]]:
        """Search the name as given, then as ``"Last, First"``.

        The snapshot matches the whole query as a substring of the stored
        title, which is ``"Last, First"`` for almost every person (22,653 of
        22,662 in the 2026-07-18 export). Live search ranks either order, so
        "Ada Lovelace" finds "Lovelace, Ada" there and not here. Measured on
        the 63 people live search found in a 100-repository run: the name as
        given finds 24, either order 54. Sources matches the query whole on
        purpose and never splits it into words, so the second order is a
        second, equally exact query, and the answer merges both.
        """
        records = self._records("search_person", {"query": query})
        reordered = last_name_first(query)
        if reordered is None:
            return records
        seen = {_person_key(record) for record in records}
        for record in self._records("search_person", {"query": reordered}):
            key = _person_key(record)
            if key not in seen:
                seen.add(key)
                records.append(record)
        return records

    def search_orgunit(self, query: str) -> list[dict[str, Any]]:
        return self._records("search_orgunit", {"query": query})

    def search_publications(self, query: str) -> list[InfosciencePublicationRecord]:
        return cast("list[InfosciencePublicationRecord]", self._records("search_publications", {"query": query}))
