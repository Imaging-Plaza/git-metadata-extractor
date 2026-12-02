"""Snapshot identity and lineage as asserted by the remote sources service."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field, field_validator, model_serializer

from git_metadata_extractor.models import DataModel


class MetadataEvidence(DataModel):
    source: str
    field: str
    value: str


class UpstreamSnapshot(DataModel):
    id: str = Field(min_length=1, max_length=2000)
    title: str | None = None
    url: str | None = None
    version: str | None = None
    date: str | None = None
    evidence: list[MetadataEvidence] = Field(default_factory=list)


class RemoteFileIdentity(DataModel):
    etag: str | None = None
    last_modified: str | None = None
    content_length: int | None = Field(default=None, ge=0)
    header_sha256: str | None = None


class ReteArtifact(DataModel):
    url: str
    format_version: str | None = None
    engine: str | None = None
    built_at: str | None = None
    identity: RemoteFileIdentity = Field(default_factory=RemoteFileIdentity)

    @field_validator("built_at")
    @classmethod
    def timestamp_has_timezone(cls, value):
        if value is not None and datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is None:
            message = "Rete build timestamp requires a timezone"
            raise ValueError(message)
        return value


class SnapshotDescriptor(DataModel):
    source: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=100)]
    id: str = Field(min_length=1, max_length=512)
    version: str = Field(min_length=1, max_length=512)
    catalog_id: str | None = Field(default=None, max_length=512)
    rete: ReteArtifact | None = None
    upstream: list[UpstreamSnapshot] = Field(default_factory=list)

    @field_validator("catalog_id")
    @classmethod
    def nonblank_catalog_id(cls, value):
        if value is not None and not value.strip():
            message = "catalog_id cannot be blank"
            raise ValueError(message)
        return value

    @model_serializer(mode="wrap")
    def omit_absent_lineage(self, handler):
        payload = handler(self)
        for field in ("catalog_id", "rete", "upstream"):
            if not payload.get(field):
                payload.pop(field, None)
        return payload

    def identity_key(self) -> tuple[str, str, str, str | None]:
        return self.source, self.id, self.version, self.catalog_id
